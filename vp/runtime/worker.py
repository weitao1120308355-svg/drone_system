"""
worker - 视觉流水线工作进程

设计：master 进程只负责 web/socket 转发（很轻），推理/后处理/编码等重活放在 worker 进程里。
每个 worker 有自己的解释器和 GIL，所以 5 路拆到 2 个进程后能真正用上多核，避免单进程
GIL 竞争（实测 5 路单进程 202fps -> 拆 3+2 进程 224fps）。

worker 与 master 的通信只有两类消息：
  master -> worker : start / stop / drone / shutdown
  worker -> master : event(socketio 事件) / stream_done / hb(心跳)
"""

import os
import queue
import threading
import time

from vp.locate.mock_telemetry import apply_mock_from_env
from vp.locate.telemetry import apply_real_telemetry
from vp.logging_config import setup_logger
from vp.streaming.sink import FrameSink, LegacySocketSink

logger = setup_logger()

DEFAULT_DRONE_INFO = {
    'horizontalSpeed': 3,
    'pitchAngle': -21,
    'gPitch': -45,
    'relativeAltitude': 50,
}


class RemoteSocketIO:
    """把 socketio.emit 转成 IPC 消息，由 master 统一发给客户端（旧单体专用）。

    只替换 emit 这一个接口，所以旧路径的代码不用改。
    """

    def __init__(self, out_queue):
        self._q = out_queue
        self.dropped = 0
        self.sent = 0

    def emit(self, event, data=None, room=None, **kwargs):
        try:
            self._q.put_nowait({
                'kind': 'event',
                'event': event,
                'data': data,
                'room': room,
            })
            self.sent += 1
        except Exception as e:  # 队列满/序列化失败都不该拖垮流水线
            self.dropped += 1
            if self.dropped % 200 == 1:
                logger.error("事件回传失败(累计 %d 次): %s", self.dropped, e)


class WorkerQueueSink(FrameSink):
    """算法服务：把 frame / reset / state 放进 mp.Queue，由 API 进程分发。

    消息里没有任何图片，队列内存占用比旧 new_frame 小一个数量级。
    """

    def __init__(self, out_queue):
        self._q = out_queue
        self.dropped = 0
        self.sent = 0

    def _put(self, payload):
        try:
            self._q.put_nowait(payload)
            self.sent += 1
        except Exception as e:
            self.dropped += 1
            if self.dropped % 200 == 1:
                logger.error("帧/状态回传失败(累计 %d 次): %s", self.dropped, e)

    def on_frame(self, job_id, message, legacy_payload=None):
        # 每帧一条，不能静默丢；队列无限长，积压由 API 侧的 WS 缓冲负责
        self._put({'kind': 'frame', 'client_id': job_id, 'message': message})

    def on_reset(self, job_id, message):
        self._put({'kind': 'reset', 'client_id': job_id, 'message': message})

    def on_state(self, job_id, state, detail):
        self._put({'kind': 'state', 'client_id': job_id, 'state': state, 'detail': detail})


def _env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"""0""", """false""", """no""", """off""", """disable""", """disabled"""}


class NullAnalyzer:
    """worker 内不做 LLM 编排，只保留 VisionModel 需要的接口。

    enable 跟随 VP_LLM_ENABLE（spawn 继承环境）：LLM 禁用 -> 不产事件。
    spilt 分支曾硬编码 False,会把池模式下的事件截图/入库/LLM 分析整条链禁掉。
"""

    enable = _env_bool("""VP_LLM_ENABLE""", True)
    hold_on = False
    active_streams_num = 0

    def add_client(self, client_id):
        pass


class WorkerStreamService:
    """VisionModel 需要的最小 StreamService 实现（active_streams / analyzer / sink）。

    output_mode:
      'legacy' → 输出走 LegacySocketSink（IPC 里的 kind='event'，旧单体行为）
      'algo'   → 输出走 WorkerQueueSink（kind='frame'/'reset'/'state'）
    """

    def __init__(self, out_queue, output_mode='legacy'):
        self.active_streams = {}
        self.analyzer = NullAnalyzer()
        self.output_mode = output_mode
        self._out = out_queue
        if output_mode == 'algo':
            self._remote = None
            self.sink = WorkerQueueSink(out_queue)
        else:
            self._remote = RemoteSocketIO(out_queue) if out_queue is not None else None
            self.sink = LegacySocketSink(lambda: self._remote)
        # 旧代码路径仍会读 _socketio（如 SnapshotReasoner），算法服务下为 None
        self._socketio = self._remote

    def get_drone_info(self, client_id):
        st = self.active_streams.get(client_id)
        return st['drone_info'] if st else dict(DEFAULT_DRONE_INFO)

    def notify(self, kind, **payload):
        if self._out is None:
            return
        try:
            self._out.put_nowait({'kind': kind, **payload})
        except Exception:
            pass


def build_vision_model(params, service):
    """按 master 下发的参数构造 VisionModel（实现在 vp/streaming/builder.py，两条路径共用）。"""
    from vp.streaming.builder import build_vision_model as _build

    return _build(params, service)


def register_stream(service, params):
    """同步登记流状态（放在命令循环里执行，保证随后到达的 stop/drone 能找到它）。"""
    cid = params['client_id']
    prev = service.active_streams.pop(cid, None)
    if prev is not None:
        prev['stop_event'].set()

    st = {
        'stop_event': threading.Event(),
        'threads': [],
        'rtsp_url': params['rtsp_url'],
        'start_time': params.get('start_time', time.time()),
        'drone_info': dict(DEFAULT_DRONE_INFO),
        'hls_url': None,
        'job_id': params.get('job_id'),
        'device_id': params.get('device_id', '001'),
        'task_name': params.get('task_name'),
    }
    service.active_streams[cid] = st
    try:
        apply_mock_from_env(service, cid)
    except Exception as error:
        logger.warning("[mock] worker 模拟遥测注入失败: %s", error)
    return st


def _handle_start(service, params, threads_map):
    from vp.streaming.service import cleanup_video_results

    cid = params['client_id']
    st = service.active_streams.get(cid)
    if st is None:
        st = register_stream(service, params)
    if st['stop_event'].is_set():      # 建模型期间已经被要求停止
        service.active_streams.pop(cid, None)
        return

    logger.info("[worker %s] 启动流 %s: %s", params.get('worker_idx'), cid, params['rtsp_url'])
    vm = build_vision_model(params, service)
    threads = vm()
    st['threads'] = threads
    st['vm'] = vm
    st['encoder'] = getattr(vm, 'async_encoder', None)

    def _watch():
        for t in threads:
            t.join()
        service.active_streams.pop(cid, None)
        if service.output_mode == 'legacy':
            # 本地录像清理只属于旧单体；算法服务不落本地视频
            try:
                cleanup_video_results(os.getenv('VP_VIDEO_RESULTS_DIR', "video_results"))
            except Exception as e:
                logger.error("清理历史视频失败: %s", e)
        threads_map.pop(cid, None)
        service.notify('stream_done', client_id=cid)
        logger.info("[worker %s] 流 %s 正常退出", params.get('worker_idx'), cid)

    watcher = threading.Thread(target=_watch, daemon=True, name=f"watch_{cid}")
    threads_map[cid] = watcher
    watcher.start()


def _handle_stop(service, client_id, job_id=None):
    st = service.active_streams.get(client_id)
    if not st:
        return
    st['stop_event'].set()
    logger.info("[worker] 收到停止命令: %s", client_id)

    # 与原来 handle_stop_stream 的语义一致：等收尾完成 -> 视需要上传 -> 通知前端
    meta = {
        'client_id': client_id,
        'job_id': job_id or st.get('job_id'),
        'start_time': time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st['start_time'])),
        'task_name': st.get('task_name'),
        'device_id': st.get('device_id'),
    }
    threads = list(st.get('threads') or [])
    video_id = meta['job_id'] or 'None'

    def _finalize():
        for t in threads:
            t.join()
        if service.output_mode == 'legacy' and os.getenv(
                'VP_VIDEO_TRANSFER_ENABLE', 'false').strip().lower() not in {
            '0', 'false', 'no', 'off', 'disable', 'disabled'
        }:
            try:
                from vp.streaming.trans_video import trans_video
                logger.info("视频传输开始: %s", video_id)
                trans_video(video_id, local_save_dir=os.getenv('VP_VIDEO_RESULTS_DIR', "video_results"))
                logger.info("视频传输完成: %s", video_id)
            except Exception as e:
                logger.error("视频传输失败 %s: %s", video_id, e)

        encoder = st.get('encoder')
        last_frame_id = 0
        if encoder is not None:
            last_frame_id = max(0, int(getattr(encoder, 'frame_seq', 1)) - 1)
        detail = {
            'state': 'stopped',
            'client_id': client_id,
            'job_id': meta['job_id'],
            'generation': getattr(encoder, 'stream_generation', None),
            'duration_s': round(time.time() - st['start_time'], 3),
            'last_frame_id': last_frame_id,
            # 旧单体仍需要 video_finished 事件
            'legacy_event': 'video_finished',
            'legacy_payload': meta,
        }
        service.sink.on_state(client_id, 'stopped', detail)

    threading.Thread(target=_finalize, daemon=True, name=f"finalize_{client_id}").start()


def worker_main(idx, cmd_queue, out_queue):
    """worker 主循环：读命令、维护本进程内的多路流水线。"""
    # 日志切到独立文件 logs/worker<idx>.log：多进程共享同一日志文件时
    # Windows 无法轮转（WinError 32），且每条日志都会刷一次 traceback
    from vp.logging_config import configure_process_logging
    configure_process_logging('worker%d' % idx)

    from vp.streaming import vision_model  # noqa: F401  预热导入，避免首个流卡在建模型

    # 输出通道由父进程通过环境变量下发：algo=算法服务，legacy=旧单体（默认）
    output_mode = os.getenv('VP_OUTPUT_MODE', 'legacy').strip().lower()
    service = WorkerStreamService(out_queue, output_mode=output_mode)
    threads_map = {}
    logger.info("[worker %d] 启动, pid=%s, 输出模式=%s", idx, os.getpid(), output_mode)

    # OCR 必须在"本进程还没有做过任何 cv2/torch 并行计算"之前初始化：
    # paddle 初始化会把 OpenMP 线程数改成 1，如果此时 OpenCV 的线程池已经跑起来了，
    # 再 setNumThreads 也恢复不了，整条流水线的 resize/letterbox/绘制会退化成单线程。
    # 提前到 worker 启动阶段做，之后 cv2 线程数就不会被影响。
    try:
        import cv2 as _cv2
        import torch as _torch
        logger.info("[worker %d] 线程数基线: cv2=%d torch=%d", idx,
                    _cv2.getNumThreads(), _torch.get_num_threads())
    except Exception:
        pass

    if os.getenv('VP_OCR_PREWARM', '1').strip().lower() not in {'0', 'false', 'no', 'off'}:
        try:
            from vp.runtime import ocr_service
            t_ocr = time.time()
            ocr_service.warmup()
            logger.info("[worker %d] OCR 预热完成, 耗时 %.1fs", idx, time.time() - t_ocr)
        except Exception as e:
            logger.warning("[worker %d] OCR 预热失败(不影响检测): %s", idx, e)

    last_hb = 0.0
    while True:
        # 心跳，供 master 判断 worker 是否还活着
        if time.time() - last_hb > 2.0:
            service.notify('hb', idx=idx)
            last_hb = time.time()

        try:
            msg = cmd_queue.get(timeout=0.5)
        except queue.Empty:
            _collect_finished(service, threads_map)
            continue
        except (EOFError, OSError):
            logger.warning("[worker %d] 命令队列已关闭, 退出", idx)
            break

        kind = msg.get('kind')
        try:
            if kind == 'start':
                msg['params']['worker_idx'] = idx
                register_stream(service, msg['params'])
                # 建模型/开流放到独立线程：一个 worker 同时收到 3 路 start 时并行启动，
                # 否则串行建模型会让第 3 路晚十几秒才出第一帧。
                threading.Thread(
                    target=_handle_start,
                    args=(service, msg['params'], threads_map),
                    daemon=True,
                    name=f"start_{msg['params'].get('client_id')}",
                ).start()
            elif kind == 'stop':
                _handle_stop(service, msg['client_id'], msg.get('job_id'))
            elif kind == 'drone':
                apply_real_telemetry(service, msg['client_id'], msg['drone_info'])
            elif kind == 'shutdown':
                logger.info("[worker %d] 收到退出命令", idx)
                for st in service.active_streams.values():
                    st['stop_event'].set()
                break
            else:
                logger.warning("[worker %d] 未知命令: %r", idx, kind)
        except Exception as e:
            logger.error("[worker %d] 处理命令 %s 失败: %s", idx, kind, e)
        _collect_finished(service, threads_map)

    # 退出前关掉本进程的 OCR 子进程，避免 master 重启后留下孤儿 paddle 进程
    try:
        from vp.runtime import ocr_service
        ocr_service.shutdown()
    except Exception as e:
        logger.debug("[worker %d] 关闭 OCR 子进程失败: %s", idx, e)

    logger.info("[worker %d] 已退出", idx)


def _collect_finished(service, threads_map):
    """回收已经结束的 watcher 线程，避免字典无限增长。"""
    for cid in [c for c, t in threads_map.items() if not t.is_alive()]:
        threads_map.pop(cid, None)
