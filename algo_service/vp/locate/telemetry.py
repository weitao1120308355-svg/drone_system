"""本轮巡检遥测的更新。

算法只接收后端推来的遥测（POST /v1/streams/{job_id}/telemetry），
不做位置模拟、不往前端推位置：这两件事都在后端（backend/streaming/telemetry.py
与 mock_telemetry.py）。
"""
import math
import threading


TELEMETRY_LOCK = threading.Lock()
_FLIGHT_FIELDS = ('horizontalSpeed', 'pitchAngle', 'gPitch', 'relativeAltitude', 'zoom', 'totalZoom')


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _position(data):
    lat = _number(data.get('lat'))
    lon = _number(data.get('lon'))
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    return lat, lon


def apply_real_telemetry(service, client_id, data):
    """把后端推来的遥测合并进 active_streams[client_id]['drone_info']。

    只更新这次给了的字段，没给的保留旧值；bool 与非法值忽略。
    """
    if not isinstance(data, dict):
        return False
    position = _position(data)
    with TELEMETRY_LOCK:
        stream = service.active_streams.get(client_id)
        if not stream or stream['stop_event'].is_set():
            return False
        info = dict(stream['drone_info'])
        for field in (*_FLIGHT_FIELDS, 'alt', 'heading'):
            value = _number(data.get(field))
            if value is not None:
                info[field] = value
        if position:
            info['lat'], info['lon'] = position
        stream['drone_info'] = info
    return True
