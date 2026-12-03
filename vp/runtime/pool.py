"""
WorkerPool - master 侧的视觉流水线进程池

master 只管：
  1) 按"最少在跑的流"把新流分配给 worker；
  2) 把 worker 回传的 socketio 事件转发给对应客户端；
  3) 转发 stop / drone_info；
  4) 心跳检测 + worker 挂掉时兜底（通知前端,重启进程）。

重活（推理/后处理/编码/推流）全部在 worker 进程里,master 的 GIL 不再被它们占用。
"""

import multiprocessing as mp
import os
import queue
import subprocess
import threading
import time

from vp.logging_config import setup_logger

logger = setup_logger()

# worker 心跳超时（秒）。默认 12s，对应"worker 起来后 2s 一次心跳"的正常节奏。
# 但 4 个 worker 同时冷启动要一起 import torch、各拉一个 OCR 子进程，
# 本机/机械盘/CPU 争抢时首帧心跳可能超过 12s，一旦超时就 4 个一起重启，
# 重启又是 4 个同时启动，永远追不上，形成重启风暴（心跳一直是旧的）。
# 所以允许用环境变量放大：VP_WORKER_HB_TIMEOUT=40
try:
    HEARTBEAT_TIMEOUT = float(os.getenv('VP_WORKER_HB_TIMEOUT', '12') or 12)
except (TypeError, ValueError):
    HEARTBEAT_TIMEOUT = 12.0
# 冷启动宽限（秒）：worker 加载模型（import torch/paddle、拉起 OCR 子进程）结束前
# 还没进主循环、还没开始发心跳。用正常的 12s/40s 判超时会把 4 个 worker 集体重启，
# 旧进程没死透、新进程又一起拉起来，内存越滚越大（2026-11-30 内存打满崩溃就是这个）。
# 收到第一个心跳后才按正常超时判断。
try:
    COLDSTART_TIMEOUT = float(os.getenv('VP_WORKER_COLDSTART_TIMEOUT', '300') or 300)
except (TypeError, ValueError):
    COLDSTART_TIMEOUT = 300.0
# 单个 worker 最多重启次数；超过就停手报错误，不让重启风暴把内存吃光。
try:
    MAX_RESTARTS = int(os.getenv('VP_WORKER_MAX_RESTARTS', '3') or 3)
except (TypeError, ValueError):
    MAX_RESTARTS = 3
# 事件队列积压告警阈值（条）。送图不节流后每帧都会过队列,
# 超过这个深度基本可以确定是上行带宽或后端消费跟不上。
BACKLOG_WARN = 300

# 实测单机（i9-14900K + RTX 5070 Ti）5 路完整流水线的总吞吐天花板约 240fps,
# 与路数无关：路数一多,总吞吐不变,只能把帧率摊薄（允许丢帧、但可能漏目标）。
CAPACITY_FPS = 240.0


def _env_int(name, default):
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning("环境变量 %s=%r 不是整数, 使用默认值 %s", name, raw, default)
        return int(default)


def free_vram_mb():
    """查询 0 号卡的空闲显存（MB）。查不到（无 nvidia-smi / 超时）时返回 None,调用方跳过检查。"""
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            text=True, timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        first = out.strip().splitlines()[0].strip()
        return int(float(first))
    except Exception as e:      # 包括 FileNotFoundError / 超时 / 非数字
        logger.debug("查询显存失败, 跳过显存检查: %s", e)
        return None



class _WorkerHandle:
    def __init__(self, idx, proc, cmd_queue):
        self.idx = idx
        self.proc = proc
        self.cmd_queue = cmd_queue
        self.clients = set()
        self.last_hb = time.time()
        self.first_hb = None   # 第一次收到心跳的时间；None 表示还在冷启动（加载模型）
        self.restarts = 0

    @property
    def load(self):
        return len(self.clients)


class WorkerPool:
    def __init__(self, size=2, streams_per_proc=3, socketio_provider=None,
                 on_stream_prepared=None, on_stream_done=None, max_streams=None,
                 handlers=None):
        self.size = max(1, int(size))
        self.streams_per_proc = max(1, int(streams_per_proc))
        # handlers（算法服务）：on_frame / on_reset / on_state，由 API 进程提供。
        # 为 None 时走旧单体的 socketio 转发路径。
        self.handlers = handlers
        # 建议总路数上限：超过只告警,不拒绝（业务侧允许丢帧,只是会漏目标）
        # 设为 0 表示不限制
        self.max_streams = int(max_streams) if max_streams else _env_int('VP_MAX_STREAMS', 8)
        if self.max_streams <= 0:
            self.max_streams = 10 ** 6
        # 接流前的最小空闲显存：低于该值直接拒绝（每个 worker 建模 + 每路编解码都要显存）
        self.min_free_vram_mb = _env_int('VP_MIN_FREE_VRAM_MB', 2048)
        self._capacity_warned = 0
        self._socketio_provider = socketio_provider or (lambda: None)
        self._on_stream_prepared = on_stream_prepared
        self._on_stream_done = on_stream_done

        self._ctx = mp.get_context('spawn')
        self._out = self._ctx.Queue()          # worker -> master（所有 worker 共用）
        self._workers = []
        self._lock = threading.Lock()
        self._running = True
        self._client_worker = {}               # client_id -> worker idx
        self._last_backlog_warn = 0.0

        # 错开启动：上一个 worker 加载完（发出第一个心跳）再拉下一个。
        # 4 个 worker 同时加载模型会把内存瞬间顶到 4 倍，把小内存的机器打死（2026-11-30 崩溃）。
        self._pending = list(range(1, self.size))
        self._workers.append(self._spawn(0))

        self._dispatcher = threading.Thread(target=self._dispatch_loop, daemon=True,
                                            name="workerpool-dispatch")
        self._dispatcher.start()
        self._monitor = threading.Thread(target=self._monitor_loop, daemon=True,
                                         name="workerpool-monitor")
        self._monitor.start()
        logger.info("WorkerPool 启动: %d 个进程, 每进程建议 <=%d 路", self.size, self.streams_per_proc)

    # ---------------------------------------------------------------- 进程管理
    def _spawn(self, idx):
        from vp.runtime.worker import worker_main

        cmd_queue = self._ctx.Queue()
        proc = self._ctx.Process(
            target=worker_main,
            args=(idx, cmd_queue, self._out),
            name=f"vp-worker-{idx}",
            # 必须非 daemon：daemon 进程不允许再创建子进程,而 worker 里要拉起
            # OCR 子进程（vp/runtime/ocr_service.py）,否则 OCR 会直接失效。
            daemon=False,
        )
        proc.start()
        logger.info("worker %d 已拉起, pid=%s", idx, proc.pid)
        return _WorkerHandle(idx, proc, cmd_queue)

    def _pick(self):
        with self._lock:
            # 优先选未超建议负载的进程里最闲的；都超了就选最闲的
            cands = [w for w in self._workers if w.proc.is_alive()]
            if not cands:
                raise RuntimeError("没有可用的 worker 进程")
            under = [w for w in cands if w.load < self.streams_per_proc]
            pool = under or cands
            return min(pool, key=lambda w: w.load)

    # ---------------------------------------------------------------- 对外接口
    def start_stream(self, params):
        cid = params['client_id']

        # 接流前先看显存：不够就直接拒绝,避免把整机跑到 OOM（会把所有流一起搞死）
        free = free_vram_mb()
        if free is not None and free < self.min_free_vram_mb:
            msg = (f"显存不足：当前空闲 {free} MB,低于启动阈值 {self.min_free_vram_mb} MB"
                   f"（正在跑 {self.active_count()} 路）。请先停止部分流后重试。")
            logger.error("拒绝接流 %s: %s", cid, msg)
            self._emit_error(cid, msg)
            return None

        handle = self._pick()
        with self._lock:
            handle.clients.add(cid)
            self._client_worker[cid] = handle.idx
        if handle.load > self.streams_per_proc:
            logger.warning("worker %d 已承载 %d 路, 超过建议值 %d, 吞吐可能下降",
                           handle.idx, handle.load, self.streams_per_proc)
        handle.cmd_queue.put({'kind': 'start', 'params': params})
        logger.info("流 %s 分配到 worker %d (当前 %d 路)", cid, handle.idx, handle.load)
        self._warn_capacity()
        return handle.idx

    def _emit_error(self, client_id, message):
        """给前端发 stream_error（前端会 alert + 复位按钮）,避免一直转圈。"""
        socketio = self._socketio_provider()
        if socketio is None:
            return
        try:
            socketio.emit('stream_error', {'client_id': client_id, 'error': message}, room=client_id)
        except Exception as e:
            logger.error("发送 stream_error 失败: %s", e)

    def _warn_capacity(self):
        """超过建议路数时提示一次（不拒绝）：总吞吐会被摊薄,按比例丢帧。"""
        active = self.active_count()
        if active <= self.max_streams:
            self._capacity_warned = 0
            return
        if active == self._capacity_warned:
            return
        self._capacity_warned = active
        est = CAPACITY_FPS / active
        logger.warning(
            "当前在跑 %d 路,超过建议上限 %d 路：单机总吞吐约 %.0f fps 会被摊薄,"
            "每路预计 %.0f fps。不足 30fps 的部分会由现有丢帧策略承担（可能漏目标）,服务仍可运行；"
            "要满帧需要减少路数或下调 CPU 侧开销。",
            active, self.max_streams, CAPACITY_FPS, est,
        )

    def stop_stream(self, client_id, job_id=None):
        handle = self._find(client_id)
        if handle is None:
            return
        handle.cmd_queue.put({'kind': 'stop', 'client_id': client_id, 'job_id': job_id})

    def drone_info(self, client_id, drone_info):
        handle = self._find(client_id)
        if handle is None:
            return
        try:
            handle.cmd_queue.put_nowait({'kind': 'drone', 'client_id': client_id,
                                         'drone_info': drone_info})
        except queue.Full:
            pass

    def has(self, client_id):
        return client_id in self._client_worker

    def active_count(self):
        with self._lock:
            return len(self._client_worker)

    def status(self):
        """给 /v1/health 用的进程池快照。"""
        with self._lock:
            workers = list(self._workers)
        alive = sum(1 for w in workers if w.proc.is_alive())
        ready = sum(1 for w in workers if w.first_hb is not None and w.proc.is_alive())
        try:
            backlog = self._out.qsize()
        except (NotImplementedError, OSError):
            backlog = None
        return {
            'size': len(workers),
            'alive': alive,
            'ready': ready,
            'backlog': backlog,
        }

    def shutdown(self):
        self._running = False
        for w in self._workers:
            try:
                w.cmd_queue.put({'kind': 'shutdown'})
            except Exception:
                pass
        for w in self._workers:
            w.proc.join(timeout=3)
            if w.proc.is_alive():
                w.proc.terminate()

    # ---------------------------------------------------------------- 内部
    def _find(self, client_id):
        idx = self._client_worker.get(client_id)
        if idx is None:
            return None
        for w in self._workers:
            if w.idx == idx:
                return w
        return None

    def _release(self, client_id):
        with self._lock:
            idx = self._client_worker.pop(client_id, None)
            if idx is None:
                return
            for w in self._workers:
                if w.idx == idx:
                    w.clients.discard(client_id)
                    break
        self._warn_capacity()

    def _dispatch_loop(self):
        while self._running:
            try:
                msg = self._out.get(timeout=0.5)
            except queue.Empty:
                self._check_backlog()
                continue
            except (EOFError, OSError):
                break
            if not isinstance(msg, dict):
                continue

            kind = msg.get('kind')
            try:
                if kind == 'event':
                    # 旧单体：worker 里的 LegacySocketSink 产出的 socketio 事件
                    self._forward(msg)
                elif kind in ('frame', 'reset', 'state'):
                    self._dispatch_algo(msg)
                elif kind == 'hb':
                    idx = msg.get('idx')
                    now_hb = time.time()
                    for w in self._workers:
                        if w.idx == idx:
                            if w.first_hb is None:
                                w.first_hb = now_hb
                            w.last_hb = now_hb
                            break
                elif kind == 'stream_done':
                    cid = msg.get('client_id')
                    self._release(cid)
                    logger.info("worker 侧流已结束: %s (剩余 %d 路)", cid, self.active_count())
                    if self._on_stream_done is not None:
                        try:
                            self._on_stream_done(cid)
                        except Exception as e:
                            logger.error("stream_done 回调失败: %s", e)
            except Exception as e:
                logger.error("WorkerPool 分发消息失败: %s", e)

    def _check_backlog(self):
        """事件队列积压告警。

        送图不节流后,worker 每帧都会把 JPEG 通过 IPC 送到 master 再 emit。
        如果上行带宽或后端消费跟不上,队列会持续增长（无上限）,
        内存和延迟都会累积 —— 这里只告警、不丢事件（后端靠这些图生成事件）。
        """
        try:
            q = self._out.qsize()
        except (NotImplementedError, OSError):
            return
        now = time.time()
        if q > BACKLOG_WARN and now - self._last_backlog_warn > 10.0:
            self._last_backlog_warn = now
            logger.warning(
                "事件队列积压 %d 条(worker->master): 上行带宽或后端消费跟不上, "
                "图片会延迟送达. 缓解方式: 提高上行带宽/后端消费速度, 或减少路数", q,
            )

    def _forward(self, msg):
        event = msg.get('event')
        data = msg.get('data')
        room = msg.get('room')
        socketio = self._socketio_provider()
        if socketio is None:
            return
        socketio.emit(event, data, room=room)
        if event == 'stream_prepared' and self._on_stream_prepared is not None:
            try:
                self._on_stream_prepared(data)
            except Exception as e:
                logger.error("stream_prepared 回调失败: %s", e)

    def _dispatch_algo(self, msg):
        """算法服务：frame / reset / state 交给 API 进程注册的 handlers。

        调度线程只做投递，不做阻塞发送（WebSocket 发送在事件循环里做）。
        """
        cid = msg.get('client_id')
        kind = msg.get('kind')
        if self.handlers is None:
            logger.debug("收到算法服务消息但未配置 handlers, 丢弃: kind=%s cid=%s", kind, cid)
            return
        try:
            if kind == 'frame':
                self.handlers.on_frame(cid, msg.get('message') or {})
            elif kind == 'reset':
                self.handlers.on_reset(cid, msg.get('message') or {})
            else:
                self.handlers.on_state(cid, msg.get('state'), msg.get('detail') or {})
        except Exception as e:
            logger.error("分发 %s 消息失败 (cid=%s): %s", kind, cid, e)

    def _monitor_loop(self):
        while self._running:
            time.sleep(2.0)
            now = time.time()
            self._spawn_next_if_ready()
            for w in self._workers:
                if not w.proc.is_alive():
                    logger.error("worker %d (pid=%s) 已退出, 正在重启", w.idx, w.proc.pid)
                    self._handle_worker_death(w)
                    continue
                if now - w.last_hb > self._hb_timeout_for(w):
                    logger.error("worker %d 心跳超时 %.0fs, 重启", w.idx, now - w.last_hb)
                    self._handle_worker_death(w)

    def _hb_timeout_for(self, w):
        """第一个心跳前按冷启动宽限判断，到了之后切换成正常心跳超时。"""
        if w.first_hb is None:
            return COLDSTART_TIMEOUT
        return HEARTBEAT_TIMEOUT

    def _spawn_next_if_ready(self):
        """上一个 worker 加载完成（第一个心跳）后才拉下一个，内存峰值只算一份 worker。"""
        if not self._pending:
            return
        last = self._workers[-1]
        if last.first_hb is None and last.proc.is_alive():
            return
        idx = self._pending.pop(0)
        self._workers.append(self._spawn(idx))

    def _handle_worker_death(self, w):
        with self._lock:
            lost = list(w.clients)
            w.clients.clear()
            for cid in lost:
                self._client_worker.pop(cid, None)

        # 通知这些流已经断了,避免一直转圈（算法服务走 handlers → 状态回调）
        socketio = self._socketio_provider()
        if socketio is not None:
            for cid in lost:
                try:
                    socketio.emit('video_finished', {'client_id': cid, 'job_id': None,
                                                     'reason': 'worker_crashed'}, room=cid)
                except Exception:
                    pass
        if self.handlers is not None:
            for cid in lost:
                try:
                    self.handlers.on_state(cid, 'failed', {'reason': 'worker_crashed'})
                except Exception:
                    pass

        # terminate 只杀 worker 自己，它拉起的 OCR 子进程会变成孤儿继续吃内存，所以杀整棵进程树
        self._kill_worker_tree(w)

        if w.restarts + 1 > MAX_RESTARTS:
            logger.error("worker %d 已重启 %d 次, 不再重启（防止重启风暴把内存吃光）。"
                         "请检查机器内存/CPU 后重启服务", w.idx, w.restarts)
            return

        try:
            new_handle = self._spawn(w.idx)
        except Exception as e:
            logger.error("重启 worker %d 失败: %s", w.idx, e)
            return
        new_handle.restarts = w.restarts + 1
        with self._lock:
            self._workers = [new_handle if x.idx == w.idx else x for x in self._workers]
        logger.warning("worker %d 已重启(第 %d 次), 丢失 %d 路流", w.idx, new_handle.restarts, len(lost))

    def _kill_worker_tree(self, w):
        """Windows 上把 worker 连同它的全部子进程（含 OCR 子进程）一起杀掉；taskkill 失败再退回 terminate。"""
        pid = w.proc.pid
        if os.name == 'nt' and pid:
            try:
                subprocess.Popen(
                    ['taskkill', '/F', '/T', '/PID', str(pid)],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
                ).wait(timeout=5)
                return
            except Exception as e:
                logger.warning("taskkill 杀 worker %d 进程树失败: %s, 退回 terminate", w.idx, e)
        try:
            if w.proc.is_alive():
                w.proc.terminate()
                w.proc.join(timeout=2)
        except Exception:
            pass
