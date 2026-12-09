"""遥测：合并到当前流、推 drone_position、转发给算法服务。

不能复用 vp/locate/telemetry.py：那份代码直接操作
stream_service.active_streams[client_id] 的字典结构，后端没有那个结构。
规则照文档 8.7 重写。
"""

import math
import time

from backend.adapters.logging import setup_logger

logger = setup_logger(__name__)

FLIGHT_FIELDS = ('horizontalSpeed', 'pitchAngle', 'gPitch', 'relativeAltitude',
                 'zoom', 'totalZoom', 'alt', 'heading')
GEO_FIELDS = ('lat', 'lon')


def _number(value):
    """bool 一律无效；转不成有限浮点数也无效。"""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def valid_position(data):
    """lat/lon 同时有效、不是 (0,0)、在经纬度范围内才算有位置。"""
    lat = _number(data.get('lat'))
    lon = _number(data.get('lon'))
    if lat is None or lon is None:
        return None
    if abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    return lat, lon


def numeric_payload(data):
    """转发给算法服务的请求体：只保留值为数字的键（文档 8.7 第 4 步）。"""
    payload = {}
    for key, value in data.items():
        number = _number(value)
        if number is not None:
            payload[key] = number
    return payload


def merge(job, data):
    """把这一包遥测合并进 job.drone_info，返回 (是否有有效位置, 应转发的数值字典)。

    只更新请求里出现的字段，没传的保留旧值；bool/非法值忽略。
    """
    if not isinstance(data, dict):
        return None, {}

    position = valid_position(data)
    payload = numeric_payload(data)
    if not payload:
        return position, {}

    with job.lock:
        info = dict(job.drone_info)
        for field in FLIGHT_FIELDS:
            value = payload.get(field)
            if value is not None:
                info[field] = value
        if position:
            info['lat'], info['lon'] = position
        job.drone_info = info
    return position, payload


def emit_position(socketio, client_id, job, position, simulated=False):
    """只把这一轮的位置发给自己房间（room=client_id）。"""
    if socketio is None or position is None or job.stop_requested:
        return
    now = time.monotonic()
    with job.lock:
        if simulated and now - job.last_position_sent < 0.2:
            return
        job.last_position_sent = now
    lat, lon = position
    socketio.emit('drone_position', {
        'client_id': client_id,
        'started_at': job.started_at_str,
        'lat': lat,
        'lon': lon,
        'simulated': simulated,
    }, room=client_id)


def handle(socketio, client_id, job, data):
    """drone_info 入口：合并 → 推前端 → 返回要转发给算法服务的字段。"""
    position, payload = merge(job, data)
    if position:
        emit_position(socketio, client_id, job, position)
    return payload
