"""
坐标映射与速度计算试验代码。

这个文件用于独立验证新的映射思路，不接入现有业务流程：
1. zoom 作用到相机焦距 fx/fy，不再用 height / zoom 近似；
2. 不在业务侧做 90 + theta 转换，直接接收无人机/云台传来的俯仰角之和；
3. 在函数内部按“负俯仰=向下看”的无人机角度定义计算地面交点；
4. 用 ray_down 阈值过滤接近地平线的反投影点；
5. 车辆位置建议使用检测框底部中心点，而不是检测框中心点。
"""

import math
from typing import Mapping, Optional, Sequence, Tuple

import numpy as np


DEFAULT_IMG_SIZE = (1920, 1080)
DEFAULT_SENSOR_SIZE_MM = (8.59, 6.44)
DEFAULT_FOCAL_LENGTH_MM = 5.6
DEFAULT_HEIGHT_BIAS = 12.0
DEFAULT_MIN_RAY_DOWN = 0.05
DEFAULT_FPS = 24.44


Point2D = Tuple[float, float]
WorldPoint = Tuple[float, float]


def _get_float(data: Mapping[str, object], key: str, default: float = 0.0) -> float:
    value = data.get(key, default)
    if value is None:
        return default
    return float(value)


def get_camera_pitch(drone_info: Mapping[str, object]) -> float:
    """
    获取用于当前试验坐标系的相机俯仰角。

    注意：这里按用户要求不再做 `90 + (...)` 的 Z 轴方向转换，
    直接使用无人机俯仰角和云台俯仰角之和。
    """
    pitch_angle = _get_float(drone_info, "pitchAngle")
    g_pitch = _get_float(drone_info, "gPitch")
    return pitch_angle + g_pitch


def get_mapping_height(
    drone_info: Mapping[str, object],
    height_bias: float = DEFAULT_HEIGHT_BIAS,
) -> float:
    """
    获取地面反投影使用的高度。

    zoom 不应该折算到高度上，所以这里只返回相对高度加高度补偿。
    """
    return _get_float(drone_info, "relativeAltitude") + height_bias


def get_box_ground_point(box: Sequence[float]) -> Point2D:
    """
    将 YOLO xywh 检测框转换为车辆地面接触点近似值。

    Args:
        box: [x_center, y_center, width, height]

    Returns:
        (x_center, y_center + height / 2)
    """
    if len(box) < 4:
        raise ValueError("box must contain x, y, w, h")

    x, y, _, h = [float(v) for v in box[:4]]
    return x, y + h / 2.0


def get_camera_intrinsics(
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
    zoom_factor: float = 1.0,
    focal_length_mm: float = DEFAULT_FOCAL_LENGTH_MM,
    sensor_size_mm: Tuple[float, float] = DEFAULT_SENSOR_SIZE_MM,
) -> Tuple[float, float, float, float]:
    """
    根据图像尺寸、传感器尺寸、焦距和变焦倍数计算相机内参。

    Returns:
        fx, fy, cx, cy
    """
    width, height = img_size
    sensor_w, sensor_h = sensor_size_mm

    cx = width / 2.0
    cy = height / 2.0
    fx = focal_length_mm * (width / sensor_w) * zoom_factor
    fy = focal_length_mm * (height / sensor_h) * zoom_factor

    return fx, fy, cx, cy


def pixel_to_world(
    pixel_xy: Sequence[float],
    drone_info: Mapping[str, object],
    zoom_factor: float,
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
    height_bias: float = DEFAULT_HEIGHT_BIAS,
    min_ray_down: float = DEFAULT_MIN_RAY_DOWN,
) -> Optional[WorldPoint]:
    """
    将图像像素坐标映射到相机局部地面坐标。

    Args:
        pixel_xy: OpenCV 图像坐标，原点在左上，x 向右，y 向下。
        drone_info: 包含 relativeAltitude、pitchAngle、gPitch 的字典。
        zoom_factor: 光学/数码变焦倍数；在这里作用到 fx/fy。
        img_size: (width, height)。
        height_bias: 高度补偿。
        min_ray_down: 射线向下分量阈值，过小表示接近地平线，不稳定。

    Returns:
        (Xw, Yw)，如果点接近地平线则返回 None。
    """
    if len(pixel_xy) < 2:
        raise ValueError("pixel_xy must contain x and y")

    u = float(pixel_xy[0])
    y_down = float(pixel_xy[1])

    fx, fy, cx, cy = get_camera_intrinsics(img_size, zoom_factor)
    x_n = (u - cx) / fx
    y_n = (y_down - cy) / fy

    pitch = math.radians(get_camera_pitch(drone_info))
    cos_pitch = math.cos(pitch)
    sin_pitch = math.sin(pitch)

    # 无人机角度约定：0° 近似水平，负数表示向下俯视。
    # 相机局部坐标：X 向右，Y 向前，Z 向下；地面为 Z=height。
    ray_right = x_n
    ray_forward = cos_pitch + y_n * sin_pitch
    ray_down = -sin_pitch + y_n * cos_pitch

    if ray_down < min_ray_down:
        return None

    mapping_height = get_mapping_height(drone_info, height_bias)
    xw = ray_right / ray_down * mapping_height
    yw = ray_forward / ray_down * mapping_height

    return xw, yw


def pixel_to_world_debug(
    pixel_xy: Sequence[float],
    drone_info: Mapping[str, object],
    zoom_factor: float,
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
    height_bias: float = DEFAULT_HEIGHT_BIAS,
    min_ray_down: float = DEFAULT_MIN_RAY_DOWN,
) -> dict:
    """
    试验用调试接口，额外返回 ray_down、归一化坐标和有效性。
    """
    u = float(pixel_xy[0])
    y_down = float(pixel_xy[1])

    fx, fy, cx, cy = get_camera_intrinsics(img_size, zoom_factor)
    x_n = (u - cx) / fx
    y_n = (y_down - cy) / fy

    theta_deg = get_camera_pitch(drone_info)
    pitch = math.radians(theta_deg)
    cos_pitch = math.cos(pitch)
    sin_pitch = math.sin(pitch)

    ray_right = x_n
    ray_forward = cos_pitch + y_n * sin_pitch
    ray_down = -sin_pitch + y_n * cos_pitch
    valid = ray_down >= min_ray_down

    world_xy = None
    if valid:
        mapping_height = get_mapping_height(drone_info, height_bias)
        world_xy = (
            ray_right / ray_down * mapping_height,
            ray_forward / ray_down * mapping_height,
        )

    return {
        "pixel_xy": (u, y_down),
        "theta_deg": theta_deg,
        "fx": fx,
        "fy": fy,
        "x_n": x_n,
        "y_n": y_n,
        "ray_down": ray_down,
        "valid": valid,
        "world_xy": world_xy,
    }


def calculate_velocity(
    world_xyt_history: Sequence[Sequence[float]],
    drone_speed: float = 0.0,
    fps: float = DEFAULT_FPS,
) -> float:
    """
    按现有项目思路计算速度，显式传入无人机速度补偿和 FPS。

    world_xyt_history 中每个点格式为 [x, y, frame_idx]。
    返回单位为 m/s；需要 km/h 时在外部乘以 3.6。
    """
    if len(world_xyt_history) < 2:
        return 0.0
    if fps <= 0:
        raise ValueError("fps must be positive")

    delta = np.array(world_xyt_history[-1], dtype=float) - np.array(
        world_xyt_history[0], dtype=float
    )
    frame_diff = delta[2]
    if frame_diff <= 0:
        return 0.0

    cost_t = frame_diff / fps
    vx = delta[0] / cost_t
    vy = delta[1] / cost_t + float(drone_speed)

    speed = float(np.sqrt(vx ** 2 + vy ** 2))
    if delta[1] < 0:
        speed = -speed
    return speed


def _format_world(world_xy: Optional[WorldPoint]) -> str:
    if world_xy is None:
        return "None/不可靠"
    return f"({world_xy[0]:8.3f}, {world_xy[1]:8.3f})"


def run_demo() -> None:
    img_size = DEFAULT_IMG_SIZE
    zoom_factor = 8.0
    sample_points = {
        "top_edge": (960, 60),
        "upper": (960, 220),
        "center": (960, 540),
        "lower": (960, 860),
        "bottom_edge": (960, 1020),
    }

    drone_cases = [
        {"name": "pitch=-30", "pitchAngle": -30, "gPitch": 0, "relativeAltitude": 50, "horizontalSpeed": 3},
        {"name": "pitch=-60", "pitchAngle": -60, "gPitch": 0, "relativeAltitude": 50, "horizontalSpeed": 3},
    ]

    print("=== 坐标映射试验：zoom 作用到 fx/fy，角度不做 90+ 转换 ===")
    print(f"img_size={img_size}, zoom_factor={zoom_factor}, height_bias={DEFAULT_HEIGHT_BIAS}")
    print(f"min_ray_down={DEFAULT_MIN_RAY_DOWN}\n")

    for drone_info in drone_cases:
        print(f"--- {drone_info['name']} ---")
        print(f"camera_pitch = {get_camera_pitch(drone_info):.2f} deg")
        print(f"mapping_height = {get_mapping_height(drone_info):.2f} m")
        for name, point in sample_points.items():
            debug = pixel_to_world_debug(point, drone_info, zoom_factor, img_size)
            print(
                f"{name:>11} pixel={point}, "
                f"ray_down={debug['ray_down']: .6f}, "
                f"valid={str(debug['valid']):5}, "
                f"world={_format_world(debug['world_xy'])}"
            )
        print()

    box = (960, 500, 120, 80)
    ground_point = get_box_ground_point(box)
    print("=== 检测框地面点试验 ===")
    print(f"box xywh={box}")
    print(f"ground point={ground_point}")

    world_history = [
        (*pixel_to_world((960, 500), drone_cases[0], zoom_factor, img_size), 0),
        (*pixel_to_world((960, 520), drone_cases[0], zoom_factor, img_size), 5),
    ]
    speed_m_s = calculate_velocity(
        world_history,
        drone_speed=drone_cases[0]["horizontalSpeed"],
        fps=DEFAULT_FPS,
    )
    print("\n=== 速度计算试验 ===")
    print(f"world_xyt_history={world_history}")
    print(f"speed={speed_m_s:.3f} m/s, {abs(speed_m_s) * 3.6:.3f} km/h")


if __name__ == "__main__":
    run_demo()
