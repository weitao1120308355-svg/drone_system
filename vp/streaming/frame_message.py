"""
旧 items_info → 新 frame 消息（v1）的纯函数。

为什么要单独一个文件：这段映射是帧对齐的唯一定义处，
放进 encoder 里就没法脱离 ffmpeg / GPU 做单元测试。

调用位置：AsyncStreamEncoder 在 frame_seq 递增的同一处（写入 ffmpeg 成功之后）
调用本函数，保证消息与视频帧一一对应。
"""

SCHEMA_VERSION = "v1"

_GEO_KEYS = ('lat', 'lon', 'alt_m', 'h_acc_m', 'v_acc_m')


def _to_float(value):
    """字符串/数字 → float；None、空串、非法值 → None。"""
    if value is None or value == '':
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _box_of(item, img_height=None):
    """取检测器输出的 [x, y, w, h]（原图像素，左上角原点）。

    优先用新增的 p_box；旧数据没有 p_box 时，从 p_location_xy（y 已翻转）+ p_w/p_h 还原，
    此时必须知道图像高度，否则返回 None。
    """
    raw = item.get('p_box')
    if isinstance(raw, (list, tuple)) and len(raw) == 4:
        vals = [_to_float(v) for v in raw]
        if all(v is not None for v in vals):
            return vals

    loc = item.get('p_location_xy')
    w = _to_float(item.get('p_w'))
    h = _to_float(item.get('p_h'))
    if not (isinstance(loc, (list, tuple)) and len(loc) == 2) or img_height is None:
        return None
    x = _to_float(loc[0])
    y_flipped = _to_float(loc[1])
    if x is None or y_flipped is None or w is None or h is None:
        return None
    return [x, float(img_height) - y_flipped, w, h]


def _ground_xy_of(item):
    """r_location_xy = [str, str] 或 [None, None] → [float, float] / None。"""
    raw = item.get('r_location_xy')
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    x = _to_float(raw[0])
    y = _to_float(raw[1])
    if x is None or y is None:
        return None
    return [x, y]


def _geo_of(item):
    """geo 原样透传其中五个字段；缺 lat/lon 或整块缺失 → None。"""
    raw = item.get('geo')
    if not isinstance(raw, dict):
        return None
    if _to_float(raw.get('lat')) is None or _to_float(raw.get('lon')) is None:
        return None
    return {key: _to_float(raw.get(key)) for key in _GEO_KEYS}


def build_item(item, seen_tracks, img_height=None):
    """单个旧 item → 新 item 字典。seen_tracks 会被就地更新（首次出现记为 new）。"""
    try:
        track_id = int(float(item.get('id')))
    except (TypeError, ValueError):
        return None

    state = 'tracked' if track_id in seen_tracks else 'new'
    seen_tracks.add(track_id)

    class_id = None
    old_class = _to_float(item.get('class'))
    if old_class is not None:
        class_id = int(old_class) - 1

    velocity = _to_float(item.get('velocity'))

    return {
        'track_id': track_id,
        'state': state,
        'class_id': class_id,
        'class_name': item.get('class_name'),
        'conf': _to_float(item.get('conf')),
        'box': _box_of(item, img_height),
        'ground_xy': _ground_xy_of(item),
        'geo': _geo_of(item),
        'velocity': None if velocity is None else round(velocity, 2),
        'pose': item.get('Pose'),
        'plate': item.get('plate'),
        'loc': item.get('loc'),
    }


def build_frame_message(
    *,
    job_id,
    generation,
    frame_id,
    captured_at,
    fps,
    measured_fps,
    speed,
    avg_speed,
    items_info,
    seen_tracks,
    img_height=None,
):
    """构造一条 7.1 的 frame 消息。

    输入：
      job_id / generation / frame_id  帧身份（frame_id 已被 ffmpeg 接受，才允许构造）
      captured_at                     ISO8601 字符串（带时区偏移）
      fps                             编码帧率（恒定）
      measured_fps                    瞬时处理帧率
      speed                           调用方遥测的水平速度，可为 None
      avg_speed                       本帧车辆平均速度（km/h）
      items_info                      旧格式的检测结果列表
      seen_tracks                     该任务已输出过的 track_id 集合（就地更新）
      img_height                      图像高度，旧数据缺 p_box 时用来还原 y
    输出：可直接 JSON 序列化的 dict（不含任何图片数据）。
    """
    items = []
    for item in items_info or []:
        built = build_item(item, seen_tracks, img_height)
        if built is not None:
            items.append(built)

    fps_int = int(fps) if fps else 0
    return {
        'type': 'frame',
        'schema': SCHEMA_VERSION,
        'job_id': job_id,
        'generation': generation,
        'frame_id': int(frame_id),
        'captured_at': captured_at,
        'output_pts_us': int(frame_id * 1000000 / fps) if fps else 0,
        'fps': fps_int,
        'measured_fps': round(float(measured_fps), 2) if measured_fps is not None else None,
        'speed': None if speed is None else round(float(speed), 3),
        'avg_speed': round(float(avg_speed or 0), 2),
        'items': items,
    }


def build_reset_message(*, job_id, generation, reason, frame_id=0):
    """7.3 的 reset 消息。ffmpeg 重启、时间轴归零时，在新 generation 的第一帧之前发。"""
    return {
        'type': 'reset',
        'job_id': job_id,
        'generation': generation,
        'reason': reason,
        'frame_id': int(frame_id),
    }
