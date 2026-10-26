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





class StreamService:
    def __init__(self):
        self.active_streams = {}
        self.connect_num = 0
        self.video_transfer_enable = _env_bool('VP_VIDEO_TRANSFER_ENABLE', False)
        self.analyzer = LLM_Analyzer()
        self._socketio = None  # 由 web 层设置
        self._stream_meta = {}
    def set_socketio(self, socketio):
        """由 web 层注入 socketio 实例，避免循环导入"""
        self._socketio = socketio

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

        thread = threading.Thread(
            target=self._process_rtsp_stream,
            args=(rtsp_url, client_id, local_video_path, task_name, height_bias, device_id),
            daemon=True,
        )
        thread.start()

        self.active_streams[client_id] = {
            'stop_event': stop_event,
            'thread': thread,
            'rtsp_url': rtsp_url,
            'start_time': time.time(),
            'drone_info': {
                'horizontalSpeed': 3,
                'pitchAngle': -21,
                'gPitch': -45,
                'relativeAltitude': 50,
            },
        }

        # 本地模拟遥测：设置了 VP_MOCK_TELEMETRY（JSON 路径或内联 JSON）时，
        # 用模拟的 lat/lon/alt/heading 覆盖上面的默认 drone_info；未设置则无操作。
        # 之后若前端推送真实遥测（drone_info()），会再次覆盖，真机数据优先。
        try:
            from vp.locate.mock_telemetry import apply_mock_from_env
            apply_mock_from_env(self, client_id)
        except Exception as e:
            logger.warning("[mock] 模拟遥测注入失败: %s", e)

        self._stream_meta[client_id] = {
            'job_id': video_id,
            'start_time': start_time,
            'task_name': task_name,
            'device_id': device_id,
        }




    def _process_rtsp_stream(self, rtsp_url, client_id, local_video_path, task_name, height_bias, device_id):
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
        pil = False
        ocr = False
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
        )
        threads = vmodel()



        for thread in threads:
            thread.join()

        if client_id in self.active_streams:
            del self.active_streams[client_id]
            self._stream_meta.pop(client_id, None)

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
            time.sleep(2)
            del self.active_streams[client_id]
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

    def handle_stop_stream(self, data, client_id):
        logger.info("接收到stop_stream命令, 视频推理停止")
        meta = self._stream_meta.get(client_id, {})
        video_id = data.get('jobId') or meta.get('job_id')

        if client_id in self.active_streams:
            self.active_streams[client_id]['stop_event'].set()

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
