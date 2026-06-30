"""
StreamService - 流媒体服务
管理所有活跃无人机流、处理请求、Socket.IO 事件分发
"""

import os
import threading
import time

from vp.llm import LLM_Analyzer
from vp.logging_config import setup_logger
logger = setup_logger()
from vp.streaming.trans_video import trans_video
from vp.streaming.vision_model import VisionModel


class StreamService:
    def __init__(self):
        self.active_streams = {}
        self.analyzer = LLM_Analyzer()
        self._socketio = None  # 由 web 层设置
    def set_socketio(self, socketio):
        """由 web 层注入 socketio 实例，避免循环导入"""
        self._socketio = socketio

    def handle_start_stream(self, data, client_id):
        rtsp_url = data.get('rtsp_url') or os.getenv('VP_DEFAULT_VIDEO')
        task_name = data.get('wayName')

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
            time.sleep(0.5)

        stop_event = threading.Event()

        thread = threading.Thread(
            target=self._process_rtsp_stream,
            args=(rtsp_url, client_id, local_video_path, task_name),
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

    def _process_rtsp_stream(self, rtsp_url, client_id, local_video_path, task_name):
        if not self.analyzer.hold_on:
            self.analyzer.hold_on = True

        if task_name is None:
            task_name = "交安设施巡查变焦-8倍"

        zoom_factor = int(task_name[-2])

        seg = False
        detect = True
        pil = False

        vmodel = VisionModel(
            source_path=rtsp_url,
            local_video_path=local_video_path,
            client_id=client_id,
            task_name=task_name,
            stream_service=self,
            pil=pil,
            seg=seg,
            detect=detect,
            zoom_factor=zoom_factor,
        )
        threads = vmodel()


        for thread in threads:
            thread.join()

        if client_id in self.active_streams:
            del self.active_streams[client_id]

        self.analyzer.add_client(client_id)   #添加LLM推理id  这里如果满足数量条件就可以直接启动推理
        self.analyzer.active_streams_num = len(self.active_streams)  #更新流数量


        logger.info("客户ID: %s 正常退出", client_id)
        logger.info("检测完成")



    def handle_connect(self, client_id):
        logger.info("客户端连接, id: %s", client_id)


    def handle_disconnect(self, client_id):
        
        logger.info("客户端断开: %s", client_id)
        if client_id in self.active_streams:
            self.active_streams[client_id]['stop_event'].set()
            time.sleep(2)
            del self.active_streams[client_id]
            self.analyzer.active_streams_num = len(self.active_streams)  #更新流数量



    def drone_info(self, data, client_id):
        
        logger.info("收到客户端: %s的飞行信息", client_id)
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
        logger.info(
            "飞行速度: %s, 飞行器俯仰角: %s, 云台俯仰角: %s, 相对高度: %s",
            speed, pitch_angle, g_pitch, relative_altitude,
        )

        if client_id in self.active_streams:
            self.active_streams[client_id]['drone_info'] = drone_info

    def handle_stop_stream(self, data, client_id):



        if client_id in self.active_streams:
            self.active_streams[client_id]['stop_event'].set()
            time.sleep(2)
            del self.active_streams[client_id]
            self.analyzer.active_streams_num = len(self.active_streams)  #更新流数量


        video_id = data.get('jobId')
        time.sleep(1)
        logger.info("视频传输开始")
        #trans_video(video_id)
        logger.info("视频传输完成")


# 全局单例
stream_service = StreamService()
