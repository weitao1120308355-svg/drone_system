"""
StreamService - 流媒体服务
管理所有活跃无人机流、处理请求、Socket.IO 事件分发
"""

import os
import threading
import time

from vp.llm import LLM_Analyzer
from vp.logging_config import setup_logger
from vp.streaming.vision_model import VisionModel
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
    def __init__(self):
        self.active_streams = {}
        self.connect_num = 0
        self.video_transfer_enable = _env_bool('VP_VIDEO_TRANSFER_ENABLE', False)
        self.analyzer = LLM_Analyzer()
        self._socketio = None  # 由 web 层设置
        self._stream_meta = {}

        # 多进程模式：VP_WORKER_PROCS > 1 时，流水线跑在 worker 进程里，
        # 本进程只做 socket 转发与负载分配（避开单进程 GIL 对 5 路并发的限制）。
        # 实测 5 路：2 进程 224fps / 3 进程 226fps / 4 进程 242fps / 5 进程 239fps，4 个封顶
        self.worker_procs = _env_int('VP_WORKER_PROCS', 4)
        self.streams_per_proc = _env_int('VP_STREAMS_PER_PROC', 2)
        self.max_streams = _env_int('VP_MAX_STREAMS', 8)
        self.pool = None

    def set_socketio(self, socketio):
        """由 web 层注入 socketio 实例，避免循环导入"""
        self._socketio = socketio
        if self.worker_procs > 1 and self.pool is None:
            self._init_pool()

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
            )
            logger.info("多进程模式已启用: %d 个 worker, 建议每进程 <=%d 路, 总路数建议 <=%d",
                        self.worker_procs, self.streams_per_proc, self.max_streams)
        except Exception as e:
            # 起不来就退回单进程内联模式，保证服务可用
            self.pool = None
            self.worker_procs = 1
            logger.error("worker 进程池启动失败, 回退到单进程模式: %s", e)

    def _on_stream_prepared(self, data):
        """worker 侧 HLS 就绪后回传，这里补到 master 的流表里供接口查询。"""
        if not data:
            return
        cid = data.get('client_id')
        st = self.active_streams.get(cid)
        if st is not None:
            st['hls_url'] = data.get('hls_url')

    def _on_stream_done(self, client_id):
        self.active_streams.pop(client_id, None)
        self._stream_meta.pop(client_id, None)
        self.analyzer.add_client(client_id)
        self.analyzer.active_streams_num = len(self.active_streams)

    def shutdown(self):
        if self.pool is not None:
            self.pool.shutdown()
            self.pool = None

    def handle_start_stream(self, data, client_id):
        rtsp_url = data.get('rtsp_url') or os.getenv('VP_DEFAULT_VIDEO')
        task_name = data.get('wayName')

        if data.get('device_id') is not None:
            device_id = str(data.get('device_id'))
            logger.info("接收到设备ID: %s", device_id)
        else:
            device_id = "001"
            logger.warning("未接收到设备ID, 使用默认值: %s", device_id)

        #获取机库高度偏差
        if data.get('height_bias') is not None:
            height_bias = data.get('height_bias')
        else:
            height_bias = 12



        start_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time()))

        if rtsp_url is None:
            logger.error("缺少RTSP地址；请在前端填写地址或设置 VP_DEFAULT_VIDEO")
            return

        logger.info("当前传入RTSP地址: %s", rtsp_url)

        video_id = data.get('jobId')
        if video_id is None:
            video_id = 'None'

        video_type = '.mp4'
        local_save_dir = os.getenv('VP_VIDEO_RESULTS_DIR', "video_results")
        os.makedirs(local_save_dir, exist_ok=True)
        local_video_path = os.path.join(local_save_dir, video_id + video_type)
        
        if not rtsp_url:
            logger.error("缺少RTSP地址")
            return

        if client_id in self.active_streams:
            self.active_streams[client_id]['stop_event'].set()
            self._stream_meta.pop(client_id, None)
            time.sleep(0.5)

        stop_event = threading.Event()

        self.active_streams[client_id] = {
            'stop_event': stop_event,
            'thread': None,
            'rtsp_url': rtsp_url,
            'start_time': time.time(),
            'drone_info': {
                'horizontalSpeed': 3,
                'pitchAngle': -21,
                'gPitch': -45,
                'relativeAltitude': 50,
            },
        }

        self._stream_meta[client_id] = {
            'job_id': video_id,
            'start_time': start_time,
            'task_name': task_name,
            'device_id': device_id,
        }

        # ---- 多进程模式：把流水线交给 worker，本进程只保留流表 ----
        if self.pool is not None:
            worker_idx = self.pool.start_stream({
                'client_id': client_id,
                'rtsp_url': rtsp_url,
                'local_video_path': local_video_path,
                'task_name': task_name,
                'height_bias': height_bias,
                'device_id': device_id,
                'job_id': video_id,
            })
            if worker_idx is None:
                # 被池子拒绝（显存不足），清理刚登记的流，前端已收到 stream_error
                self.active_streams.pop(client_id, None)
                self._stream_meta.pop(client_id, None)
                return
            self.active_streams[client_id]['worker'] = worker_idx
            if os.getenv('VP_MOCK_TELEMETRY'):
                logger.warning("[mock] 池模式下模拟遥测不生效（worker 遥测表独立）: %s", client_id)
            return

        # ---- 单进程内联模式：同样做显存保护 ----
        from vp.runtime.pool import free_vram_mb

        free = free_vram_mb()
        need = _env_int('VP_MIN_FREE_VRAM_MB', 2048)
        if free is not None and free < need:
            msg = (f"显存不足：当前空闲 {free} MB，低于启动阈值 {need} MB。"
                   f"请先停止部分流后重试。")
            logger.error("拒绝接流 %s: %s", client_id, msg)
            self.active_streams.pop(client_id, None)
            self._stream_meta.pop(client_id, None)
            if self._socketio is not None:
                try:
                    self._socketio.emit('stream_error',
                                        {'client_id': client_id, 'error': msg}, room=client_id)
                except Exception as e:
                    logger.error("发送 stream_error 失败: %s", e)
            return

        thread = threading.Thread(
            target=self._process_rtsp_stream,
            args=(rtsp_url, client_id, local_video_path, task_name, height_bias, device_id, video_id),
            daemon=True,
        )
        thread.start()
        self.active_streams[client_id]['thread'] = thread

        # 本地模拟遥测：设置了 VP_MOCK_TELEMETRY（JSON 路径或内联 JSON）时，
        # 用模拟的 lat/lon/alt/heading 覆盖上面的默认 drone_info；未设置则无操作。
        # 之后若前端推送真实遥测（drone_info()），会再次覆盖，真机数据优先。
        try:
            from vp.locate.mock_telemetry import apply_mock_from_env
            apply_mock_from_env(self, client_id)
        except Exception as e:
            logger.warning("[mock] 模拟遥测注入失败: %s", e)




    def _process_rtsp_stream(self, rtsp_url, client_id, local_video_path, task_name, height_bias, device_id, job_id):
        if self.analyzer.enable and not self.analyzer.hold_on:
            self.analyzer.hold_on = True

        if task_name is None:
            task_name = "交安设施巡查变焦-8倍"

        try:
            zoom_factor = int(task_name[-2])
        except (TypeError, ValueError, IndexError):
            zoom_factor = 8

        seg = False
        detect = True
        # ocr=True：OCR 已移到独立子进程（vp/runtime/ocr_service.py），不再占主循环 GIL；
        # pil=True：配合 FastAnnotator 快绘制，标牌行为与 spilt 分支一致（见 NO_TEXT_CLASSES）
        pil = True
        ocr = True
        vmodel = VisionModel(
            source_path=rtsp_url,
            local_video_path=local_video_path,
            client_id=client_id,
            task_name=task_name,
            stream_service=self,
            pil=pil,
            seg=seg,
            ocr=ocr,
            detect=detect,
            zoom_factor=zoom_factor,
            height_bias=height_bias,
            device_id=device_id,
            job_id=job_id,  # 启动请求的 jobId，随 stream_prepared/new_frame 下发
        )
        threads = vmodel()

        # 获取 hls_url 直接在前端展示处理完成之后的视频流
        self.active_streams[client_id]['hls_url'] = vmodel.async_encoder.hls_url

        for thread in threads:
            thread.join()

        if client_id in self.active_streams:
            del self.active_streams[client_id]
            self._stream_meta.pop(client_id, None)

        # 本段视频保存完成后清理: 视频超过 50 个时删除最早保存的
        cleanup_video_results(os.getenv('VP_VIDEO_RESULTS_DIR', 'video_results'))

        self.analyzer.add_client(client_id)   #添加LLM推理id  这里如果满足数量条件就可以直接启动推理
        self.analyzer.active_streams_num = len(self.active_streams)  #更新流数量


        logger.info("客户ID: %s 正常退出", client_id)
        logger.info("检测完成")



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
        
        logger.debug("收到客户端: %s的飞行信息", client_id)
        speed = data.get('horizontalSpeed')
        pitch_angle = data.get('pitchAngle')
        g_pitch = data.get('gPitch')
        relative_altitude = data.get('relativeAltitude')

        drone_info = {
            'horizontalSpeed': speed,
            'pitchAngle': pitch_angle,
            'relativeAltitude': relative_altitude,
            'gPitch': g_pitch,
        }
        logger.debug(
            "飞行速度: %s, 飞行器俯仰角: %s, 云台俯仰角: %s, 相对高度: %s",
            speed, pitch_angle, g_pitch, relative_altitude,
        )

        if client_id in self.active_streams:
            self.active_streams[client_id]['drone_info'] = drone_info
            # 真机遥测优先：停掉本地 mock 的逐帧刷新（若未启用则无操作）
            from vp.locate.mock_telemetry import uninstall
            uninstall(self, client_id)

        # 多进程模式：飞行信息要转给对应的 worker（速度/坐标换算在 worker 里用）
        if self.pool is not None:
            self.pool.drone_info(client_id, drone_info)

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







# 全局单例
stream_service = StreamService()
