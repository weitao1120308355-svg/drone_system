"""GPS 位置模拟：没有真机时，后端按配置生成遥测，走正常链路推给算法。

真实链路：前端 Socket.IO `drone_info` -> telemetry.handle -> algo.push_telemetry
模拟链路：MockDroneTelemetry.drone_info_at(t) -> manager.drone_info（同一个入口）

这样模拟数据与真实数据走完全相同的通道：前端照样收到 drone_position，
算法照样从 /v1/streams/{job_id}/telemetry 拿到 lat/lon/heading，不需要为模拟另开一条路。

开关：环境变量 BE_MOCK_TELEMETRY
  - 值为 JSON 文件路径  -> 读文件里的参数
  - 值为内联 JSON 字符串 -> 直接用
  - 未设置或为空        -> 不模拟
"""

import json
import math
import os
import threading
import time

from backend.core.logging import setup_logger

logger = setup_logger(__name__)

MOCK_ENV = 'BE_MOCK_TELEMETRY'


class MockDroneTelemetry:
    """按直线匀速飞行生成 drone_info。t=0 时飞机在 dock 正上方。

    参数全部显式给出，便于闭环自检：
      dock_lat/dock_lon/dock_alt  停机坪位置与海拔（海拔为 MSL，米）
      flight_alt                 相对 dock 的飞行高度（米）
      speed_mps                  沿航向的平飞速度（m/s），0 = 悬停
      heading_deg                航向（0=北，顺时针）
      pitch_deg                  相机俯仰（负=向下）
      total_zoom                 总变焦（建议用标定档 1/5/7/8）
      height_bias                dock 高于监测路面的高差
    """

    def __init__(
        self,
        dock_lat: float,
        dock_lon: float,
        dock_alt: float,
        flight_alt: float = 80.0,
        speed_mps: float = 0.0,
        heading_deg: float = 90.0,
        pitch_deg: float = -45.0,
        total_zoom: float = 5.0,
        fps: float = 24.44,
        height_bias: float = 0.0,
    ):
        self.dock_lat = float(dock_lat)
        self.dock_lon = float(dock_lon)
        self.dock_alt = float(dock_alt)
        self.flight_alt = float(flight_alt)
        self.speed = float(speed_mps)
        self.heading = float(heading_deg)
        self.pitch = float(pitch_deg)
        self.total_zoom = float(total_zoom)
        self.fps = float(fps)
        self.height_bias = float(height_bias)

    def drone_info_at(self, t: float) -> dict:
        """t 秒时的 drone_info。字段与真实遥测同构。"""
        dist = self.speed * max(0.0, float(t))
        heading = math.radians(self.heading)
        # ENU 偏移（米）-> 经纬度（小区域线性近似，模拟场景 <1km 足够）
        d_east = dist * math.sin(heading)
        d_north = dist * math.cos(heading)
        mlat = 111_132.0
        mlon = 111_412.0 * math.cos(math.radians(self.dock_lat))
        return {
            'pitchAngle': self.pitch,
            'gPitch': 0.0,
            'relativeAltitude': self.flight_alt,
            'horizontalSpeed': round(self.speed * 3.6, 2),   # km/h，与线上一致
            'zoom': self.total_zoom,
            'totalZoom': self.total_zoom,
            'lat': self.dock_lat + d_north / mlat,
            'lon': self.dock_lon + d_east / mlon,
            'alt': self.dock_alt + self.flight_alt,
            'heading': self.heading,
        }

    def drone_info_frame(self, frame_idx: int) -> dict:
        return self.drone_info_at(frame_idx / self.fps)


def load_from_env():
    """按 BE_MOCK_TELEMETRY 构造模拟器；没配或配错都返回 None（不模拟）。"""
    raw = (os.getenv(MOCK_ENV) or '').strip()
    if not raw:
        return None
    try:
        if os.path.exists(raw):
            with open(raw, 'r', encoding='utf-8') as f:
                params = json.load(f)
        else:
            params = json.loads(raw)
        return MockDroneTelemetry(**params)
    except Exception as exc:
        logger.error('%s 解析失败，不模拟：%s', MOCK_ENV, exc)
        return None


def start_feeder(manager, client_id: str, job, mock, interval: float = 0.2):
    """起后台线程按时间推进生成遥测，交给 manager.drone_info 走正常链路。

    真实遥测优先：一旦发现 job.drone_info 里的坐标不是本线程上次推的那组，
    说明前端推了真机数据，模拟立即让路退出。
    """
    def _run():
        started = time.time()
        last = None
        while not job.stop_requested:
            info = mock.drone_info_at(time.time() - started)
            if last is not None:
                current = job.drone_info or {}
                if current.get('lat') != last['lat'] or current.get('lon') != last['lon']:
                    logger.info('[%s] 检测到真实遥测，停止模拟', client_id)
                    return
            try:
                manager.drone_info(client_id, info)
            except Exception as exc:
                logger.error('[%s] 模拟遥测推送失败: %s', client_id, exc)
                return
            last = info
            time.sleep(interval)

    thread = threading.Thread(target=_run, name='mock-telemetry-%s' % client_id, daemon=True)
    thread.start()
    logger.info('[%s] GPS 位置模拟已启动（每 %.1fs 一包）', client_id, interval)
    return thread
