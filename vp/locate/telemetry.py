"""本轮巡检遥测的更新和无人机位置推送。"""

import math
import threading
import time
from datetime import datetime


MOCK_KEY = '_mock_telemetry'
TELEMETRY_LOCK = threading.Lock()
_FLIGHT_FIELDS = ('horizontalSpeed', 'pitchAngle', 'gPitch', 'relativeAltitude', 'zoom', 'totalZoom')
_GEO_FIELDS = ('lat', 'lon', 'alt', 'heading')


def inspection_started_at(start_time):
    return datetime.fromtimestamp(start_time).strftime('%Y-%m-%d_%H-%M-%S-%f')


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


def emit_drone_position(service, client_id, stream, position, *, simulated=False):
    """只将这一轮的位置发给自己的 Socket.IO 房间。模拟位置最多每秒推送五次。"""
    socketio = getattr(service, '_socketio', None)
    if socketio is None or stream['stop_event'].is_set():
        return
    now = time.monotonic()
    if simulated and now - stream.get('_last_position_sent', float('-inf')) < 0.2:
        return
    lat, lon = position
    socketio.emit('drone_position', {
        'client_id': client_id,
        'started_at': inspection_started_at(stream['start_time']),
        'lat': lat,
        'lon': lon,
        'simulated': simulated,
    }, room=client_id)
    stream['_last_position_sent'] = now


def apply_real_telemetry(service, client_id, data, *, publish=True):
    """保留旧包未提供的飞行参数，有效真机坐标到达后结束本轮模拟。"""
    if not isinstance(data, dict):
        return False
    position = _position(data)
    with TELEMETRY_LOCK:
        stream = service.active_streams.get(client_id)
        if not stream or stream['stop_event'].is_set():
            return False
        info = dict(stream['drone_info'])
        if position and stream.pop(MOCK_KEY, None) is not None:
            for field in _GEO_FIELDS:
                info.pop(field, None)
        for field in (*_FLIGHT_FIELDS, 'alt', 'heading'):
            value = _number(data.get(field))
            if value is not None:
                info[field] = value
        if position:
            info['lat'], info['lon'] = position
        stream['drone_info'] = info
        if position and publish:
            emit_drone_position(service, client_id, stream, position)
    return True
