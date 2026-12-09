"""
StreamService - 流媒体服务

两种用法：
  1) 旧单体（vp_main.py）：StreamService() 默认构造，注入 socketio 后
     输出走 LegacySocketSink，行为与改造前一致。
  2) 算法服务（algo_main.py）：StreamService(with_analyzer=False, algo_mode=True)，
     不建 LLM_Analyzer、不写本地视频、不截图、不碰数据库；
     由 bootstrap() 启动 worker 进程池，输出走注入的 sink（HubSink / WorkerQueueSink）。
"""

import os
import threading
import time

from vp.locate.mock_telemetry import apply_mock_from_env
from vp.locate.telemetry import apply_real_telemetry
from vp.logging_config import setup_logger
from vp.streaming.builder import build_vision_model
from vp.streaming.sink import LegacySocketSink

logger = setup_logger()


def _env_bool(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off", "disable", "disabled"}


def _env_int(name, default):
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning("环境变量 %s=%r 不是整数, 使用默认值 %s", name, raw, default)
        return int(default)


class _NullAnalyzer:
    """算法服务不加载 LLM 分析器，但要满足 VisionModel 对 analyzer 的最小依赖。"""

    enable = False
    hold_on = False
    active_streams_num = 0

    def add_client(self, client_id):
        pass


# video_results 中最多保留的视频数量，超过时自动删除最早保存的
MAX_VIDEOS_IN_RESULTS = 50


def cleanup_video_results(local_save_dir, max_videos=MAX_VIDEOS_IN_RESULTS):
    """
    当视频目录下保存的视频超过 max_videos 个时，按保存时间从最早开始删除，直到不再超限。
    """
    try:
        files = [f for f in os.listdir(local_save_dir) if f.lower().endswith('mp4')]
    except OSError as e:
        logger.error("读取视频目录失败 %s: %s", local_save_dir, e)
        return

    if len(files) <= max_videos:
        return

    paths = [os.path.join(local_save_dir, f) for f in files]
    try:
        paths.sort(key=lambda p: os.path.getmtime(p))  # 最早的在前
    except OSError as e:
        logger.error("获取视频保存时间失败: %s", e)
        return

    to_delete = paths[:len(paths) - max_videos]
    for p in to_delete:
        try:
            os.remove(p)
            logger.info("视频数量超过 %d 个，已删除最早保存的视频: %s", max_videos, p)
        except OSError as e:
            logger.error("删除旧视频失败 %s: %s", p, e)


class StreamService:
    def __init__(self, with_analyzer=True, algo_mode=False):
        self.active_streams = {}
        self.connect_num = 0
        self.algo_mode = bool(algo_mode)
        self._stream_meta = {}
        self._socketio = None  # 由 web 层设置（旧单体）
        self.sink = None       # 输出通道，见 vp/streaming/sink.py

        if with_analyzer:
            # 旧单体的 LLM_Analyzer 已删除：事件分析与截图归后端（backend/analysis）。
            # 参数保留只为兼容既有调用方，实际恒为 _NullAnalyzer。
            self.analyzer = _NullAnalyzer()
        else:
            self.analyzer = _NullAnalyzer()

        self.video_transfer_enable = _env_bool('VP_VIDEO_TRANSFER_ENABLE', False)

        # 多进程模式：VP_WORKER_PROCS > 1 时，流水线跑在 worker 进程里，
        # 本进程只做转发与负载分配（避开单进程 GIL 对 5 路并发的限制）。
        self.worker_procs = _env_int('VP_WORKER_PROCS', 4)
        self.streams_per_proc = _env_int('VP_STREAMS_PER_PROC', 2)
        self.max_streams = _env_int('VP_MAX_STREAMS', 8)
        self.pool = None
        self._pool_handlers = None

    # ------------------------------------------------------------ 启动 / 关闭
    def set_socketio(self, socketio):
        """旧单体：注入 socketio 实例，并（多进程时）拉起 worker 池。"""
        self._socketio = socketio
        self.sink = LegacySocketSink(lambda: self._socketio)
        if self.pool is None and self.worker_procs > 1:
            self._init_pool()

    def bootstrap(self):
        """算法服务：不依赖 socketio 也要把进程池拉起来。

        如果不单独提供这个方法，池只会在 set_socketio() 里初始化，
        算法服务没有 socketio → 进程池永远不启动，静默退化成单进程。
        """
        if self.pool is not None:
            return
        if self.worker_procs > 1:
            self._init_pool()
        else:
            logger.info("VP_WORKER_PROCS=1, 算法服务使用进程内联模式")

    def set_pool_handlers(self, handlers):
        """算法服务：frame/reset/state 的接收方（任务表 + FrameHub + 回调）。"""
        self._pool_handlers = handlers
        if self.pool is not None:
            self.pool.handlers = handlers

    def _init_pool(self):
        from vp.runtime.pool import WorkerPool

        try:
            self.pool = WorkerPool(
                size=self.worker_procs,
                streams_per_proc=self.streams_per_proc,
                socketio_provider=lambda: self._socketio,
                on_stream_prepared=self._on_stream_prepared,
                on_stream_done=self._on_stream_done,
                max_streams=self.max_streams,
                handlers=self._pool_handlers,
            )
            logger.info("多进程模式已启用: %d 个 worker, 建议每进程 <=%d 路, 总路数建议 <=%d",
                        self.worker_procs, self.streams_per_proc, self.max_streams)
        except Exception as e:
            # 起不来就退回单进程内联模式，保证服务可用
            self.pool = None
            self.worker_procs = 1
            logger.error("worker 进程池启动失败, 回退到单进程模式: %s", e)

    def _on_stream_prepared(self, data):
        """worker 侧 HLS 就绪后回传，这里补到 master 的流表里供接口查询（旧单体）。"""
        if not data:
            return
        cid = data.get('client_id')
        st = self.active_streams.get(cid)
        if st is not None:
            st['hls_url'] = data.get('hls_url')

    def _on_stream_done(self, client_id):
        self.active_streams.pop(client_id, None)
        self._stream_meta.pop(client_id, None)
        if self.analyzer.enable or self.algo_mode:
            self.analyzer.add_client(client_id)
            self.analyzer.active_streams_num = len(self.active_streams)

    def shutdown(self):
        if self.pool is not None:
            self.pool.shutdown()
            self.pool = None

    # ------------------------------------------------------------ 起流
    def start_stream(self, params):
        """登记流状态并按参数启动流水线（池 / 内联两种模式）。

        params 必含：client_id、rtsp_url；其余见 vp/streaming/builder.py。
        返回：worker_idx（池模式）、'inline'（内联）、None（被拒绝，例如显存不足）。
        """
        cid = params['client_id']
        rtsp_url = params['rtsp_url']

        prev = self.active_streams.pop(cid, None)
        if prev is not None:
            prev['stop_event'].set()
            self._stream_meta.pop(cid, None)
            time.sleep(0.5)

        st = {
            'stop_event': threading.Event(),
            'thread': None,
            'rtsp_url': rtsp_url,
            'start_time': params.get('start_time') or time.time(),
            'drone_info': {
                'horizontalSpeed': 3,
                'pitchAngle': -21,
                'gPitch': -45,
                'relativeAltitude': 50,
            },
        }
        self.active_streams[cid] = st

        # ---- 多进程模式：把流水线交给 worker，本进程只保留流表 ----
        if self.pool is not None:
            params['start_time'] = st['start_time']
            try:
                worker_idx = self.pool.start_stream(params)
            except Exception as e:
                logger.error("分配 worker 失败: %s", e)
                self.active_streams.pop(cid, None)
                return None
            if worker_idx is None:
                # 被池子拒绝（显存不足），清理刚登记的流
                self.active_streams.pop(cid, None)
                return None
            st['worker'] = worker_idx
            return worker_idx

        # ---- 单进程内联模式：同样做显存保护 ----
        from vp.runtime.pool import free_vram_mb

        free = free_vram_mb()
        need = _env_int('VP_MIN_FREE_VRAM_MB', 2048)
        if free is not None and free < need:
            msg = (f"显存不足：当前空闲 {free} MB，低于启动阈值 {need} MB。"
                   f"请先停止部分流后重试。")
            logger.error("拒绝接流 %s: %s", cid, msg)
            self.active_streams.pop(cid, None)
            if self._socketio is not None:
                try:
                    self._socketio.emit('stream_error', {'client_id': cid, 'error': msg}, room=cid)
                except Exception as e:
                    logger.error("发送 stream_error 失败: %s", e)
            return None

        thread = threading.Thread(target=self._process_rtsp_stream, args=(params,), daemon=True)
        st['thread'] = thread

        # 本地模拟遥测：设置了 VP_MOCK_TELEMETRY 时覆盖默认 drone_info；真机遥测优先
        try:
            apply_mock_from_env(self, cid)
        except Exception as e:
            logger.warning("[mock] 模拟遥测注入失败: %s", e)
        thread.start()
        return 'inline'

    def _process_rtsp_stream(self, params):
        """进程内联跑一路流水线（旧单体默认走这里；算法服务在 VP_WORKER_PROCS=1 时走这里）。"""
        cid = params['client_id']

        if not self.algo_mode and self.analyzer.enable and not self.analyzer.hold_on:
            self.analyzer.hold_on = True

        vm = build_vision_model(params, self)
        threads = vm()

        # 旧单体要看 HLS 地址（前端直接播）
        if not self.algo_mode and cid in self.active_streams:
            self.active_streams[cid]['hls_url'] = vm.async_encoder.hls_url

        for thread in threads:
            thread.join()

        if cid in self.active_streams:
            del self.active_streams[cid]
            self._stream_meta.pop(cid, None)

        if not self.algo_mode:
            # 本段视频保存完成后清理: 视频超过 50 个时删除最早保存的
            cleanup_video_results(os.getenv('VP_VIDEO_RESULTS_DIR', 'video_results'))
            self.analyzer.add_client(cid)
            self.analyzer.active_streams_num = len(self.active_streams)
        elif self.sink is not None:
            # 内联模式下没有 worker 回传，停止/结束状态在这里补发
            encoder = getattr(vm, 'async_encoder', None)
            detail = {
                'state': 'stopped',
                'client_id': cid,
                'job_id': params.get('job_id'),
                'generation': getattr(encoder, 'stream_generation', None),
                'duration_s': round(time.time() - (params.get('start_time') or time.time()), 3),
                'last_frame_id': max(0, int(getattr(encoder, 'frame_seq', 1)) - 1) if encoder else 0,
            }
            self.sink.on_state(cid, 'stopped', detail)

        logger.info("客户ID: %s 正常退出", cid)
        logger.info("检测完成")

    # ------------------------------------------------------------ 旧单体入口
    def handle_start_stream(self, data, client_id):
        """旧单体 Socket.IO 入口：把前端参数翻译成统一的 params 再起流。"""
        rtsp_url = data.get('rtsp_url') or os.getenv('VP_DEFAULT_VIDEO')
        task_name = data.get('wayName')

        if data.get('device_id') is not None:
            device_id = str(data.get('device_id'))
            logger.info("接收到设备ID: %s", device_id)
        else:
            device_id = "001"
            logger.warning("未接收到设备ID, 使用默认值: %s", device_id)

        height_bias = data.get('height_bias') if data.get('height_bias') is not None else 12

        start_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time()))

        if not rtsp_url:
            logger.error("缺少RTSP地址；请在前端填写地址或设置 VP_DEFAULT_VIDEO")
            return

        logger.info("当前传入RTSP地址: %s", rtsp_url)

        video_id = data.get('jobId') or 'None'

        local_save_dir = os.getenv('VP_VIDEO_RESULTS_DIR', "video_results")
        os.makedirs(local_save_dir, exist_ok=True)
        local_video_path = os.path.join(local_save_dir, video_id + '.mp4')

        task_name = task_name or "交安设施巡查变焦-8倍"
        try:
            zoom_factor = int(task_name[-2])
        except (TypeError, ValueError, IndexError):
            zoom_factor = 8

        params = {
            'client_id': client_id,
            'job_id': video_id,
            'rtsp_url': rtsp_url,
            'local_video_path': local_video_path,
            'task_name': task_name,
            'height_bias': height_bias,
            'device_id': device_id,
            'zoom_factor': zoom_factor,
            'ocr': True,
            'start_time': time.time(),
            # 旧单体：保持录像 + 事件截图 + 本地 HLS 路径
            'enable_snapshot': True,
            'enable_local_video': True,
        }
        started = self.start_stream(params)
        if started is None:
            return
        # 起流成功后再登记元信息（start_stream 里面会清掉上一条同名流的元信息）
        self._stream_meta[client_id] = {
            'job_id': video_id,
            'start_time': start_time,
            'task_name': task_name,
            'device_id': device_id,
        }

    def handle_connect(self, client_id):
        self.connect_num += 1
        logger.info("客户端连接, id: %s, 当前连接数量: %d", client_id, self.connect_num)

    def handle_disconnect(self, client_id):

        self.connect_num = max(0, self.connect_num - 1)
        logger.info("客户端断开: %s, 当前连接数量: %d", client_id, self.connect_num)
        if client_id in self.active_streams:
            self.active_streams[client_id]['stop_event'].set()
            if self.pool is not None:
                self.pool.stop_stream(client_id)
            time.sleep(2)
            self.active_streams.pop(client_id, None)
            self._stream_meta.pop(client_id, None)
            self.analyzer.active_streams_num = len(self.active_streams)  #更新流数量

        logger.info("当前推理视频流数量: %d", len(self.active_streams))

    def drone_info(self, data, client_id):
        # 算法服务不推 drone_position（调用方自己持有遥测），只有旧单体才 publish
        updated = apply_real_telemetry(self, client_id, data,
                                       publish=self.pool is None and not self.algo_mode)
        if updated and self.pool is not None:
            # worker 统一处理定位、模拟切换，保持同一连接的发包顺序。
            self.pool.drone_info(client_id, data)

    def stop_stream(self, client_id, job_id=None):
        """算法服务停止入口：池模式转发给 worker，内联模式只置停止标志（线程自己收尾）。"""
        st = self.active_streams.get(client_id)
        if st is not None:
            st['stop_event'].set()
        if self.pool is not None:
            self.pool.stop_stream(client_id, job_id)

    def handle_stop_stream(self, data, client_id):
        logger.info("接收到stop_stream命令, 视频推理停止")
        meta = self._stream_meta.get(client_id, {})
        video_id = data.get('jobId') or meta.get('job_id')

        if client_id in self.active_streams:
            self.active_streams[client_id]['stop_event'].set()

        # 多进程模式：停止/收尾/上传都在 worker 里做，video_finished 由 worker 回传
        if self.pool is not None:
            self.pool.stop_stream(client_id, video_id)
            return

        time.sleep(1)
        if self.video_transfer_enable:
            logger.info("视频传输开始")
            from vp.streaming.trans_video import trans_video
            trans_video(video_id, local_save_dir=os.getenv('VP_VIDEO_RESULTS_DIR', "video_results"))
            logger.info("视频传输完成")
        else:
            logger.info("视频传输已禁用: VP_VIDEO_TRANSFER_ENABLE=false")

        socketio = getattr(self, '_socketio', None)
        if socketio is not None:
            socketio.emit('video_finished', {
                'client_id': client_id,
                'job_id': video_id,
                'start_time': meta.get('start_time'),
                'task_name': meta.get('task_name'),
                'device_id': meta.get('device_id'),
            }, room=client_id)
        self._stream_meta.pop(client_id, None)


class _LazyStreamService:
    """延迟构造的全局单例。

    第一次访问才真正建 StreamService（旧单体已删除，现在只有算法服务在用）。
    算法服务虽然也 import 了 vp.streaming，但从不碰这个单例，
    所以不会在 API 进程里拉起一个用不到的 LLM 分析器线程。
    """

    def __init__(self):
        self._instance = None

    def _get(self):
        if self._instance is None:
            self._instance = StreamService()
        return self._instance

    def __getattr__(self, name):
        return getattr(self._get(), name)


# 旧单体全局单例（vp/web 与 vp/streaming/__init__ 依赖这个名字）
stream_service = _LazyStreamService()
