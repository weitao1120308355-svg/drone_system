"""
本地模拟遥测：模拟视频 / 无真机时，生成与真实遥测同构的 drone_info。

真实链路：DJI 云 API / Dock SDK 逐帧推送 位置+姿态 → active_streams[client_id]['drone_info']
本地模拟：MockDroneTelemetry 生成同样的 dict（含经纬度换算需要的 lat/lon/alt/heading），
          通过 apply_to_stream() 注入同一条通道，下游代码零修改。

模拟场景（直线匀速飞行，参数全部显式给出，便于闭环自检）：
  - dock 位置/海拔 显式指定
  - 飞行高度（相对 dock）、航向、俯仰、总变焦、速度 全部可配
  - t=0 时飞机位于 dock 正上方
"""

import math
import os
from vp.locate.telemetry import MOCK_KEY, TELEMETRY_LOCK, emit_drone_position
from vp.logging_config import setup_logger

logger = setup_logger()


class MockDroneTelemetry:
    def __init__(
        self,
        dock_lat: float,
        dock_lon: float,
        dock_alt: float,          # dock 海拔 (MSL, 米)
        flight_alt: float = 80.0, # 相对 dock 的飞行高度 (米) = relativeAltitude
        speed_mps: float = 0.0,   # 沿航向的平飞速度 (m/s)；0 = 悬停
        heading_deg: float = 90.0,# 航向 (0=北, 顺时针)
        pitch_deg: float = -45.0, # 相机俯仰 (负=向下)
        total_zoom: float = 5.0,  # 总变焦（建议用标定档 1/5/7/8）
        fps: float = 24.44,
        height_bias: float = 0.0, # dock 高于监测路面的高差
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

    # ---------- 核心：某时刻的 drone_info ----------
    def drone_info_at(self, t: float) -> dict:
        """t 秒时的 drone_info。t=0 时飞机在 dock 正上方。"""
        dist = self.speed * max(0.0, float(t))   #计算总偏移距离
        h = math.radians(self.heading)  #航向  
        # ENU 偏移（米）→ 经纬度（小区域线性近似，与 geodetic.py 同精度量级）
        d_east = dist * math.sin(h)
        d_north = dist * math.cos(h)
        mlat = 111_132.0  # m/deg 纬度（近似，mock 场景 <1km 足够）
        mlon = 111_412.0 * math.cos(math.radians(self.dock_lat))
        return {
            # ---- 与老遥测同构的字段（vision_model 现有逻辑依赖）----
            "pitchAngle": self.pitch,
            "gPitch": 0.0,
            "relativeAltitude": self.flight_alt,
            "horizontalSpeed": round(self.speed * 3.6, 2),  # km/h，与线上一致
            "zoom": self.total_zoom,
            "totalZoom": self.total_zoom,
            # ---- 经纬度换算新增字段（真实链路来自 DJI 云 API 位置）----
            "lat": self.dock_lat + d_north / mlat,
            "lon": self.dock_lon + d_east / mlon,
            "alt": self.dock_alt + self.flight_alt,
            "heading": self.heading,
        }

    def drone_info_frame(self, frame_idx: int) -> dict:
        return self.drone_info_at(frame_idx / self.fps)

    # ---------- 注入现有链路 ----------
    @staticmethod
    def apply_to_stream(stream_service, client_id: str, drone_info: dict):
        """写进 active_streams[client_id]['drone_info']（_get_drone_info 的读取位置）。"""
        streams = getattr(stream_service, "active_streams", None)
        if not streams or client_id not in streams:
            logger.warning("[mock] active_streams 中没有 client_id=%s，无法注入遥测", client_id)
            return False
        streams[client_id]["drone_info"] = drone_info
        logger.info("[mock] 已注入模拟遥测 client=%s lat=%.6f lon=%.6f heading=%.1f pitch=%.1f zoom=%s",
                    client_id, drone_info["lat"], drone_info["lon"],
                    drone_info["heading"], drone_info["pitchAngle"], drone_info.get("zoom"))
        return True

    def apply(self, stream_service, client_id: str, t: float = 0.0):
        return self.apply_to_stream(stream_service, client_id, self.drone_info_at(t))


# ---------- 逐帧驱动（配合 vision_model 的帧循环） ----------
def install(stream_service, client_id: str, mock: "MockDroneTelemetry",
            t: float = 0.0) -> bool:
    """
    注入 t 时刻遥测并注册 mock 对象。
    注册后帧循环（vision_model.post_process_thread）每帧调 update_frame 按轨迹刷新
    lat/lon；收到有效真机坐标时停止模拟。
    """
    streams = getattr(stream_service, "active_streams", None)
    if not streams or client_id not in streams:
        logger.warning("[mock] active_streams 中没有 client_id=%s，无法注入遥测", client_id)
        return False
    info = mock.drone_info_at(t)
    with TELEMETRY_LOCK:
        entry = streams.get(client_id)
        if not entry or 'lat' in entry['drone_info']:
            return False
        entry['drone_info'] = info
        entry[MOCK_KEY] = mock
    logger.info("[mock] 已注入模拟遥测（逐帧刷新）client=%s lat=%.6f lon=%.6f "
                "heading=%.1f pitch=%.1f speed=%.1fm/s",
                client_id, info["lat"], info["lon"],
                info["heading"], info["pitchAngle"], mock.speed)
    return True


def update_frame(stream_service, client_id: str, frame_idx: int) -> bool:
    """
    帧循环每帧调用：按 frame_idx/fps 刷新 drone_info（轨迹推进）。
    mock 未注册时直接返回 False，无任何副作用。
    """
    streams = getattr(stream_service, "active_streams", None)
    entry = streams.get(client_id) if streams else None
    mock = entry.get(MOCK_KEY) if entry else None
    if mock is None:
        return False
    info = mock.drone_info_frame(frame_idx)
    with TELEMETRY_LOCK:
        if streams.get(client_id) is not entry or entry.get(MOCK_KEY) is not mock:
            return False
        entry['drone_info'] = info
        # 独立模拟脚本也能调用 update_frame，只有真实巡检流需要对外推送位置。
        if 'start_time' in entry and 'stop_event' in entry:
            emit_drone_position(stream_service, client_id, entry, (info['lat'], info['lon']), simulated=True)
    logger.debug("[mock] 逐帧遥测 client=%s t=%.2fs lat=%.6f lon=%.6f",
                 client_id, frame_idx / mock.fps, info["lat"], info["lon"])
    return True


# ---------- 环境变量一键注入（服务进程内调用） ----------
MOCK_ENV = 'VP_MOCK_TELEMETRY'


def apply_mock_from_env(stream_service, client_id: str, t: float = 0.0) -> bool:
    """
    读取环境变量 VP_MOCK_TELEMETRY：
      - 值是 JSON 文件路径 → 读文件里的参数
      - 值是内联 JSON 字符串 → 直接用
      参数 = MockDroneTelemetry 的构造参数（dock_lat/dock_lon/dock_alt/
            flight_alt/heading_deg/pitch_deg/total_zoom/height_bias/speed_mps）
    成功则把 t=0 时刻的模拟遥测写进 active_streams[client_id]['drone_info']，
    并注册 mock 对象供帧循环逐帧刷新（见 install/update_frame）。
    未设置该变量或 client 不存在 → 不做任何事，返回 False。
    """
    import json as _json

    raw = os.getenv(MOCK_ENV)
    if not raw or not raw.strip():
        return False
    text = raw.strip()
    if os.path.exists(text):
        with open(text, 'r', encoding='utf-8') as f:
            params = _json.load(f)
    else:
        params = _json.loads(text)
    mock_obj = MockDroneTelemetry(**params)
    return install(stream_service, client_id, mock_obj, t=t)
