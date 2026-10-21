"""
M4TD（DJI Matrice 4TD，Dock 3）坐标转换模块。

与老无人机坐标转换 (vp/utils/coord_velocity_experiment.py) 的输入输出格式保持一致：
  - pixel_to_world(pixel_xy, drone_info, ...) -> (Xw, Yw) | None
  - get_box_ground_point(box) -> (x, y)
  - calculate_velocity(world_xyt_history, drone_speed, fps) -> float  (m/s)
  - drone_info 仍用 pitchAngle / gPitch / relativeAltitude / horizontalSpeed
角度约定也沿用老试验代码：负俯仰 = 向下看，pitch = pitchAngle + gPitch，
相机局部系 X 向右、Y 向前、Z 向下，地面为 Z = H。

与老代码的唯一本质差异在内参来源：
  - 老无人机：单相机，sensor_size_mm + focal_length_mm + 标量 zoom_factor。
  - M4TD：三个定焦 prime（广角 / 中长焦 / 长焦），无变焦镜头。

内参来源（当前优先级）：
  1) 实测焦距查表 F_CALIB_TABLE（首选）：对实际使用的 4 个总变焦档位（1/5/7/8×），
     用"已知尺寸物体在已知高度下的像素宽高"反推 f = 像素×距离÷真实尺寸，运行时按
     total_zoom 命中即直接取用（见 get_calibrated_focal）。替代下面 DFOV 通用公式——
     各档实测 f 并不严格按光学倍率线性（广角 f/倍率≈850，长焦 f/倍率≈1000）。
  2) DFOV 解析（fallback）：未命中实测档位时，由 DFOV + 全画幅尺寸 + 流分辨率反推
     fx/fy（约 2-4% 不确定），数字变焦 digital_zoom 精确乘到 fx/fy（中心裁切恒等式）。

DFOV fallback 的 f_base 用官方 DFOV 解析得到（约 2-4% 不确定，主要来自
DFOV 取整，以及 M4TD 广角 82° 与 24mm 等效的轻微不自洽）。
实测广角 f_base 后填入 F_BASE_OVERRIDE["wide"]，中长焦 / 长焦会按精确光学比值
(70/24, 168/24) 自动推导——见 get_f_base。
"""

import math
from typing import Mapping, Optional, Sequence, Tuple

import numpy as np


# ---------------- M4TD 相机配置（DJI Dock 3 官网 specs）----------------
# DFOV：4:3 全画幅视场角（度，已确认是全画栏而非 16:9 流）；
# full_wh：全画幅照片尺寸 (Ws, Hs)，均 4:3。
M4TD_CAMERAS = {
    "wide":        {"dfov": 82.0, "full_wh": (8064, 6048)},  # 1/1.3" 48MP, 24mm 等效
    "medium_tele": {"dfov": 35.0, "full_wh": (8064, 6048)},  # 1/1.3" 48MP, 70mm 等效
    "tele":        {"dfov": 15.0, "full_wh": (8192, 6144)},  # 1/1.5" 48MP, 168mm 等效
}

# 相对广角的光学倍率（等效焦距比），用于把"总变焦"分解成 相机 × 数字裁切。
# 三个 prime 的纯光学点即 1× / 2.9167× / 7×；其余倍率为光学×数字混合。
OPTICAL_MULT = {
    "wide": 1.0,
    "medium_tele": 70.0 / 24.0,   # ≈ 2.9167
    "tele": 168.0 / 24.0,          # = 7.0
}

# 拿不到相机标识时，按总变焦推断 prime 的切换点（总变焦 >= 该值即切到更长焦 prime）。
# 默认按光学倍率切换（"最小数字裁切"原则：z>=2.9167 用中长焦、z>=7 用长焦，数字裁切最小）。
# 注意：广角/中长焦都是 48MP，lossless 数字范围 ~4.2×，DJI 实际 wide->medium 切换可能略晚，
# 所以 2.9~4× 区间推断不可靠。尽量在已知 prime 档位工作（1× 或 7×+），或实测后微调本阈值。
CAMERA_SWITCH_ZOOM = (70.0 / 24.0, 168.0 / 24.0)  # (wide->medium_tele, medium_tele->tele)

DEFAULT_IMG_SIZE = (1920, 1080)
# height_bias = (dock/起飞点高程) - (监测路面高程)。
# dock 与路面同高时为 0；dock 装在楼顶/高台高于路面时填该高差（老代码里的 12 多半就是这种场地偏置）。
DEFAULT_HEIGHT_BIAS = 0.0
DEFAULT_MIN_RAY_DOWN = 0.05
DEFAULT_FPS = 24.44

# nadir 实测标定后，把测得的 f_base 填进来覆盖解析值；留 None 用解析。
# 填写约定：按 DEFAULT_IMG_SIZE（1920×1080）的流像素填。运行时按实际 img_size 自动缩放，
# 所以 1080p 标的值在 720p 下也对（中长焦/长焦按精确光学比值 70/24, 168/24 自动推导）。
# 若实测时用的是 720p，先换算回 1080p 再填：f_base_1080 = f_base_720 × (1920/1280)。
F_BASE_OVERRIDE: Mapping[str, Optional[float]] = {
    "wide": None,
    "medium_tele": None,
    "tele": None,
}


# ---------------- 实测焦距查表（按总变焦反推，替代 DFOV 通用公式）----------------
# 思路：不再用 DFOV 解析的通用焦距，而是对实际使用的几个变焦档位，用"已知尺寸物体
# 在已知高度下的像素宽高"反推焦距 f = 像素尺寸 × 距离 ÷ 真实尺寸，运行时按总变焦查表。
# 仅下面 4 个档位有实测；其余档位先不管，回退到下面的 DFOV 解析路径。

# 标定物真实 宽×高（米）。像素宽/高比约 1.06，故真实宽略大于高（7× 实测完美自洽）。
CALIB_OBJECT_SIZE_M = (3.1, 2.9)
# 像素测量时的流分辨率；f 会按运行时 img_size 自动缩放，所以 720p 标的值在 1080p 下也对。
CALIB_IMG_SIZE = (1280, 720)
# total_zoom -> (无人机高度/垂直距离 m, 物体像素宽, 物体像素高)。均 nadir 实测，距离=高度。
F_CALIB_MEASUREMENTS = {
    1.0: (20.0, 131, 124),   # 20m 广角(1×)
    2.0: (30.0, 217, 204),   # 30m 中长焦(2×)
    3.0: (30.0, 332, 310),   # 30m 3x
    4.0: (70.0, 187, 176),   # 70m 4x
    5.0: (70.0, 227, 214),   # 70m 5×
    6.0: (70.0, 263, 248),   # 70m 6×（预估）
    7.0: (70.0, 310, 290),   # 70m 7×
    8.0: (80.0, 310, 292),   # 80m 8×
    9.0: (80.0, 347, 327),   # 80m 9×
    10.0: (80.0, 381, 362),  # 80m 10×
}
# total_zoom 与标定档位的容差；|tz - 档位| <= 该值才算命中（取最近档位）。
ZOOM_MATCH_TOL = 0.1


def _compute_focal_table() -> Mapping[float, float]:
    """由实测像素宽高反推各档焦距（@ CALIB_IMG_SIZE）。
    f = 像素宽 × 距离 ÷ 真实宽，以及 像素高 × 距离 ÷ 真实高；方形像素取两者平均。
    """
    s_w, s_h = CALIB_OBJECT_SIZE_M
    table: dict = {}
    for zoom, (dist, pw, ph) in F_CALIB_MEASUREMENTS.items():
        fx = pw * dist / s_w
        fy = ph * dist / s_h
        table[float(zoom)] = (fx + fy) / 2.0
    return table


# 各档实测焦距（流像素，@ CALIB_IMG_SIZE）。import 时算好，运行时直接查表。
F_CALIB_TABLE: Mapping[float, float] = _compute_focal_table()


def _match_calibrated_zoom(total_zoom: Optional[float]) -> Optional[float]:
    """total_zoom 命中某个标定档位（容差内取最近）-> 返回该档位；否则 None。"""
    if total_zoom is None:
        return None
    tz = float(total_zoom)
    matched: Optional[float] = None
    best_err: Optional[float] = None
    for z in F_CALIB_TABLE:
        err = abs(tz - z)
        if best_err is None or err < best_err:
            best_err, matched = err, z
    if matched is None or (best_err or 0.0) > ZOOM_MATCH_TOL:
        return None
    return matched


def get_calibrated_focal(
    total_zoom: Optional[float],
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
) -> Optional[Tuple[float, float, float, float]]:
    """
    total_zoom 命中标定档位 -> 返回 (fx, fy, cx, cy)，按运行时 img_size 缩放；否则 None。
    fx=fy=实测焦距（方形像素），主点在画面中心（中心裁切假设）。
    """
    matched = _match_calibrated_zoom(total_zoom)
    if matched is None:
        return None
    scale = img_size[0] / CALIB_IMG_SIZE[0]
    f = F_CALIB_TABLE[matched] * scale
    W, H = img_size
    return f, f, W / 2.0, H / 2.0


Point2D = Tuple[float, float]
WorldPoint = Tuple[float, float]


def _get_float(data: Mapping[str, object], key: str, default: float = 0.0) -> float:
    value = data.get(key, default)
    if value is None:
        return default
    return float(value)


def get_camera_pitch(drone_info: Mapping[str, object]) -> float:
    """相机俯仰角（度）。约定与老代码一致：负值 = 向下看，= pitchAngle + gPitch。"""
    return _get_float(drone_info, "pitchAngle") + _get_float(drone_info, "gPitch")


def get_mapping_height(
    drone_info: Mapping[str, object],
    height_bias: float = DEFAULT_HEIGHT_BIAS,
) -> float:
    """地面反投影用的高度 = relativeAltitude + height_bias。"""
    return _get_float(drone_info, "relativeAltitude") + height_bias


def get_f_base(
    camera: str,
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
) -> float:
    """
    该 prime 在指定流分辨率下的基准焦距 f_base（流像素，1× 数字变焦）。

    优先级：
      1) F_BASE_OVERRIDE["wide"] 已填（nadir 实测）→ 广角用实测值，
         中长焦/长焦按精确光学比值 (70/24, 168/24) 推导；
      2) F_BASE_OVERRIDE[camera] 单独填了 → 直接用；
      3) 否则由官方 DFOV + 全画幅尺寸 + 保宽裁高解析。
    """
    W, _ = img_size
    scale_from_default = W / DEFAULT_IMG_SIZE[0]  # 1080p=1.0, 720p≈0.6667

    wide_override = F_BASE_OVERRIDE.get("wide")
    if wide_override is not None:
        f_base_at_default = float(wide_override) if camera == "wide" \
            else float(wide_override) * OPTICAL_MULT[camera]
        return f_base_at_default * scale_from_default

    if F_BASE_OVERRIDE.get(camera) is not None:
        return float(F_BASE_OVERRIDE[camera]) * scale_from_default

    cfg = M4TD_CAMERAS[camera]
    Ws, Hs = cfg["full_wh"]
    # 4:3 全画幅 DFOV → 传感器像素焦距
    f_full = (math.hypot(Ws, Hs) / 2.0) / math.tan(math.radians(cfg["dfov"]) / 2.0)
    # 4:3 → 16:9 保宽裁高：流像素焦距 = f_full × (流宽 / 全画栏宽)
    return f_full * (W / Ws)


def get_camera_intrinsics(
    camera: str,
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
    digital_zoom: float = 1.0,
) -> Tuple[float, float, float, float]:
    """
    返回 (fx, fy, cx, cy)。方形像素（fx=fy），主点在画面中心（中心裁切假设）。
    digital_zoom 精确乘到 fx/fy（数字变焦 = 中心裁切，恒等式）。
    """
    W, H = img_size
    f_base = get_f_base(camera, img_size)
    fx = fy = f_base * float(digital_zoom)
    return fx, fy, W / 2.0, H / 2.0


def infer_camera(total_zoom: Optional[float]) -> str:
    """
    无相机标识时，仅凭总变焦推断当前 prime。
    返回 "wide" / "medium_tele" / "tele"。切换点见 CAMERA_SWITCH_ZOOM。
    """
    tz = float(total_zoom) if total_zoom else 1.0
    m_switch, t_switch = CAMERA_SWITCH_ZOOM
    if tz < m_switch:
        return "wide"
    if tz < t_switch:
        return "medium_tele"
    return "tele"


def resolve_zoom(
    camera: Optional[str],
    total_zoom: Optional[float],
) -> Tuple[str, float]:
    """
    把 (相机, 总变焦) 解析成 (相机, 数字裁切倍数)。
      - camera 明确给出且在配置里 -> 直接用；
      - 否则用 infer_camera(total_zoom) 按总变焦推断 prime；
      - digital_zoom = max(1, total_zoom / OPTICAL_MULT[camera])。
    """
    cam = camera if camera in M4TD_CAMERAS else infer_camera(total_zoom)
    tz = float(total_zoom) if total_zoom else 1.0
    digital_zoom = max(1.0, tz / OPTICAL_MULT[cam])
    return cam, digital_zoom


def _resolve_intrinsics(
    camera: Optional[str],
    digital_zoom: Optional[float],
    total_zoom: Optional[float],
    drone_info: Mapping[str, object],
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
) -> dict:
    """
    解析 (fx, fy, cx, cy) 及来源。优先级：
      1) total_zoom（参数没给则从 drone_info 读 "zoom"/"totalZoom"）命中实测焦距查表
         -> 直接用实测 f（按 img_size 缩放），source="calibrated"；
      2) 否则回退 DFOV 路径：digital_zoom 显式给则用 (camera, digital_zoom)，
         否则 resolve_zoom(camera, total_zoom) 推断，source="dfov"。
    返回 dict: fx/fy/cx/cy, source, matched_zoom, camera, digital_zoom。
    """
    tz = total_zoom
    if tz is None:
        tz = drone_info.get("zoom") if drone_info.get("zoom") else drone_info.get("totalZoom")

    matched = _match_calibrated_zoom(tz) #查表得到的放大倍数
    if matched is not None:
        fx, fy, cx, cy = get_calibrated_focal(matched, img_size)   #若图片和1280 * 720 对不上，则计算等比例内参
        return {"fx": fx, "fy": fy, "cx": cx, "cy": cy,
                "source": "calibrated", "matched_zoom": matched,
                "camera": None, "digital_zoom": None}

    if digital_zoom is not None:
        cam = camera if camera in M4TD_CAMERAS else "wide"
        dz = float(digital_zoom)
    else:
        cam, dz = resolve_zoom(camera, tz)
    fx, fy, cx, cy = get_camera_intrinsics(cam, img_size, dz)
    return {"fx": fx, "fy": fy, "cx": cx, "cy": cy,
            "source": "dfov", "matched_zoom": None,
            "camera": cam, "digital_zoom": dz}


def get_box_ground_point(box: Sequence[float]) -> Point2D:
    """
    YOLO xywh 检测框 → 车辆地面接触点近似 (x_center, y_center + height/2)。
    与老代码完全一致。
    """
    if len(box) < 4:
        raise ValueError("box must contain x, y, w, h")
    x, y, _, h = [float(v) for v in box[:4]]
    return x, y + h / 2.0


def pixel_to_world(
    pixel_xy: Sequence[float],
    drone_info: Mapping[str, object],
    camera: Optional[str] = None,
    digital_zoom: Optional[float] = None,
    total_zoom: Optional[float] = None,
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
    height_bias: float = DEFAULT_HEIGHT_BIAS,
    min_ray_down: float = DEFAULT_MIN_RAY_DOWN,
) -> Optional[WorldPoint]:
    """
    图像像素 → 相机局部地面坐标 (Xw, Yw)；射线接近地平线返回 None。

    输入输出格式与老无人机 pixel_to_world 一致：
      pixel_xy: (u, v) OpenCV 像素坐标，原点左上，x 向右 y 向下。
      drone_info: 含 pitchAngle / gPitch / relativeAltitude 的字典。
      返回: (Xw, Yw) 或 None。

    替换老代码第 3 个参数 zoom_factor（标量）的，是 camera + digital_zoom + total_zoom：
      camera: 当前 prime；给 None 则按 total_zoom 推断。
      digital_zoom: 该 prime 内的数字裁切倍数；给 None 则用 (camera, total_zoom) 推断。
      total_zoom: 遥测的混合总变焦；参数没给则从 drone_info 的 "zoom"/"totalZoom" 读。
    内参优先用实测焦距查表：total_zoom 命中 1/5/7/8× 即直接取实测 f（见
    get_calibrated_focal），未命中才回退 camera+digital_zoom 的 DFOV 解析。所以实际
    使用的 4 个档位只需传 total_zoom，无需传 camera。
    拿不到相机标识时，只传 total_zoom（或放进 drone_info）即可，函数按 CAMERA_SWITCH_ZOOM
    推断 prime 并算出 digital_zoom。注意 2.9~4× 区间推断不可靠。
    最简调用 pixel_to_world(pixel_xy, drone_info) 等价于广角 1×。
    """
    if len(pixel_xy) < 2:
        raise ValueError("pixel_xy must contain x and y")

    u = float(pixel_xy[0])
    y_down = float(pixel_xy[1])

    # 内参：优先实测焦距查表（按 total_zoom），未命中回退 DFOV 解析。
    intr = _resolve_intrinsics(camera, digital_zoom, total_zoom, drone_info, img_size)
    fx, fy, cx, cy = intr["fx"], intr["fy"], intr["cx"], intr["cy"]
    
    x_n = (u - cx) / fx
    y_n = (y_down - cy) / fy

    pitch = math.radians(get_camera_pitch(drone_info))
    cos_pitch = math.cos(pitch)
    sin_pitch = math.sin(pitch)

    # 相机局部系：X 右、Y 前、Z 下；地面 Z = H。负俯仰 = 向下看（与老试验代码一致）
    # 这一步直接计算相机中心射线向量在世界坐标系下的方向向量
    ray_right = x_n
    ray_forward = cos_pitch + y_n * sin_pitch
    ray_down = -sin_pitch + y_n * cos_pitch



    if ray_down < min_ray_down:
        return None

    mapping_height = get_mapping_height(drone_info, height_bias)
    xw = ray_right / ray_down * mapping_height     #P(t)=t⋅(ray_right, ray_forward, ray_down) 射线方程； t = mapping_height / ray_down 根据mapping_height求t,再解出xw和yw
    yw = ray_forward / ray_down * mapping_height
    return xw, yw


def pixel_to_world_debug(
    pixel_xy: Sequence[float],
    drone_info: Mapping[str, object],
    camera: Optional[str] = None,
    digital_zoom: Optional[float] = None,
    total_zoom: Optional[float] = None,
    img_size: Tuple[int, int] = DEFAULT_IMG_SIZE,
    height_bias: float = DEFAULT_HEIGHT_BIAS,
    min_ray_down: float = DEFAULT_MIN_RAY_DOWN,
) -> dict:
    """调试接口，额外返回相机、内参、归一化坐标、ray_down、有效性。"""
    u = float(pixel_xy[0])
    y_down = float(pixel_xy[1])

    intr = _resolve_intrinsics(camera, digital_zoom, total_zoom, drone_info, img_size)
    fx, fy, cx, cy = intr["fx"], intr["fy"], intr["cx"], intr["cy"]
    cam, dz = intr["camera"], intr["digital_zoom"]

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
        "focal_source": intr["source"],
        "matched_zoom": intr["matched_zoom"],
        "camera": cam,
        "digital_zoom": dz,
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


def _trimmed_mean(values: Sequence[float], trim_ratio: float = 0.2) -> float:
    """去尾平均：排序后砍掉两端各 trim_ratio 比例的数据，取中间部分的平均。"""
    n = len(values)
    if n == 0:
        raise ValueError("values must not be empty")
    sorted_v = sorted(values)
    k = int(n * trim_ratio)
    middle = sorted_v[k:n - k] if n - 2 * k > 0 else sorted_v
    return float(np.mean(middle))


def calculate_velocity(
    world_xyt_history: Sequence[Sequence[float]],
    drone_speed: float = 0.0,
    fps: float = DEFAULT_FPS,
    min_time_span: float = 0.0,
    trim_ratio: float = 0.2,
) -> Optional[float]:
    """
    速度计算：窗口内相邻点两两组成区间算出 (vx, vy)，再做去尾平均。
    world_xyt_history 中每个点为 [x, y, frame_idx]；返回 m/s（需 km/h 外部 ×3.6）。

    为什么不用首末端点法：窗口存了 N 个点却只用 2 个，单个坏点（框跳变/
    ID 切换/遥测台阶）就 100% 污染结果。为什么不用纯平均：平均对高斯噪声
    最优，但对单向污染无界（一个坏区间就能把均值拖到几十 km/h）。去尾平均
    砍掉两端各 trim_ratio 的区间后取平均，干净时接近平均的最优性，污染时
    只要坏区间占比 < trim_ratio 就不影响结果。
    注意必须对 (vx, vy) 分量分别聚合（往返跳变正负可抵消），不能对速率
    标量聚合（无法抵消且低速时恒正偏）。

    min_time_span: 首末点最小时间跨度（秒）。映射噪声（米级）大小基本固定，
    速度误差 ≈ 噪声/Δt，跨度越短放大越狠（frame_diff=1 时 2 m 噪声 ≈ 176 km/h
    假速度）。跨度不足返回 None，表示"数据不足，本次不计算"，
    调用方应沿用上次有效速度而不是显示 0。
    """
    if len(world_xyt_history) < 2:
        return None
    if fps <= 0:
        raise ValueError("fps must be positive")

    points = np.asarray(world_xyt_history, dtype=float)
    delta = points[-1] - points[0]
    frame_diff = delta[2]
    if frame_diff <= 0:
        return None

    cost_t = frame_diff / fps
    if cost_t < min_time_span:
        return None

    # 相邻点两两组成区间，各自算 (vx, vy)；frame_idx 不前进的区间跳过
    vx_list = []
    vy_list = []
    for dx, dy, df in np.diff(points, axis=0):
        if df <= 0:
            continue
        dt = df / fps
        vx_list.append(dx / dt)
        vy_list.append(dy / dt)

    if not vx_list:
        return None

    vx = _trimmed_mean(vx_list, trim_ratio)
    vy = _trimmed_mean(vy_list, trim_ratio) + float(drone_speed)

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

    print("=== M4TD 坐标转换：DFOV 反推内参，camera + digital_zoom 替换标量 zoom ===")
    print(f"img_size={img_size}, height_bias={DEFAULT_HEIGHT_BIAS}, min_ray_down={DEFAULT_MIN_RAY_DOWN}")
    for cam in M4TD_CAMERAS:
        fx, fy, cx, cy = get_camera_intrinsics(cam, img_size, 1.0)
        print(f"  [{cam}] dfov={M4TD_CAMERAS[cam]['dfov']:.0f}°  f_base={get_f_base(cam, img_size):.1f}px  "
              f"fx=fy={fx:.1f}  cx={cx:.0f} cy={cy:.0f}")
    print()

    # 分辨率自适应：1080p / 720p 下 f_base 随流宽缩放，GSD 不同，但地面幅宽（光学 FOV）相同
    print("=== 分辨率自适应（广角 1×，H=50m）===")
    for wh in [(1920, 1080), (1280, 720)]:
        fb = get_f_base("wide", wh)
        H = 50.0
        print(f"  {wh[0]}x{wh[1]}: f_base={fb:.1f}px  GSD={H / fb * 100:.2f}cm/px  "
              f"地面幅宽={H * wh[0] / fb:.1f}m  (幅宽与分辨率无关，应相同)")
    print()

    # 仅凭总变焦推断 prime（拿不到相机标识时的实际场景）
    print("=== 仅凭 total_zoom 推断 prime（无相机标识）===")
    print(f"  切换点: wide->medium={CAMERA_SWITCH_ZOOM[0]:.4f}×, medium->tele={CAMERA_SWITCH_ZOOM[1]:.4f}×")
    for tz in [1.0, 2.0, 2.9167, 4.0, 7.0, 28.0, 112.0]:
        cam, dz = resolve_zoom(None, tz)
        print(f"  total_zoom={tz:>7.4f}×  ->  camera={cam:<12} digital_zoom={dz:.4f}×  "
              f"(f_eff={get_f_base(cam, img_size) * dz:.1f}px)")
    print("  注: 2.9~4× 区间 wide/medium 推断不可靠，尽量在 1× 或 7×+ 工作。")
    print()

    # 实测焦距查表：4 个档位用实测 f，其余回退 DFOV
    print("=== 实测焦距查表（按总变焦，替代 DFOV 通用公式）===")
    print(f"  标定物真实尺寸={CALIB_OBJECT_SIZE_M} m, 标定分辨率={CALIB_IMG_SIZE}, 容差={ZOOM_MATCH_TOL}")
    for z in sorted(F_CALIB_TABLE):
        dist, pw, ph = F_CALIB_MEASUREMENTS[z]
        f_def = get_calibrated_focal(z, img_size)[0]
        print(f"  {z:g}×  测量={dist}m,{pw}×{ph}px  ->  f@{CALIB_IMG_SIZE[0]}p={F_CALIB_TABLE[z]:.1f}px  "
              f"fx@{img_size[0]}p={f_def:.1f}px")
    for tz in [1.0, 5.0, 7.0, 8.0, 6.0]:
        intr = _resolve_intrinsics(None, None, tz,
                                   {"pitchAngle": -90, "gPitch": 0, "relativeAltitude": 70}, img_size)
        tag = f"命中{intr['matched_zoom']:g}×" if intr["matched_zoom"] is not None else "回退DFOV"
        print(f"  total_zoom={tz:g}× -> {intr['source']}({tag}), fx={intr['fx']:.1f}px")
    print()

    for drone_info in drone_cases:
        print(f"--- {drone_info['name']}  (camera=wide, digital_zoom=1) ---")
        print(f"camera_pitch = {get_camera_pitch(drone_info):.2f} deg, "
              f"mapping_height = {get_mapping_height(drone_info):.2f} m")
        for name, point in sample_points.items():
            debug = pixel_to_world_debug(point, drone_info, camera="wide", img_size=img_size)
            print(f"{name:>11} pixel={point}, ray_down={debug['ray_down']: .6f}, "
                  f"valid={str(debug['valid']):5}, world={_format_world(debug['world_xy'])}")
        print()

    # 数字变焦精确性：nadir 下中心裁切，离轴地面坐标应精确随 dz 缩为 1/z
    nadir = {"pitchAngle": -90, "gPitch": 0, "relativeAltitude": 50, "horizontalSpeed": 0}
    p = (960 + 200, 540)  # 画面中心右侧 200px
    w1 = pixel_to_world(p, nadir, camera="wide", digital_zoom=1.0, img_size=img_size)
    w2 = pixel_to_world(p, nadir, camera="wide", digital_zoom=2.0, img_size=img_size)
    print("=== 数字变焦精确性（nadir 中心裁切恒等式）===")
    print(f"pixel={p}, dz=1 -> {_format_world(w1)}")
    print(f"pixel={p}, dz=2 -> {_format_world(w2)}  (应精确等于 dz=1 的一半)")

    # F_BASE_OVERRIDE 演示：实测广角后，中长焦/长焦按精确光学比值自动推导
    print("\n=== F_BASE_OVERRIDE 演示（实测广角 → 自动推另外两个）===")
    F_BASE_OVERRIDE["wide"] = 1400.0  # 假设 nadir 实测广角 f_base
    for cam in M4TD_CAMERAS:
        fb = get_f_base(cam, img_size)
        print(f"  [{cam}] f_base = {fb:.1f}px  (相对广角 {fb / get_f_base('wide', img_size):.4f})")
    F_BASE_OVERRIDE["wide"] = None  # 还原为解析值

    box = (960, 500, 120, 80)
    ground_point = get_box_ground_point(box)
    print("\n=== 检测框地面点 ===")
    print(f"box xywh={box}  ground point={ground_point}")

    world_history = [
        (*pixel_to_world((960, 500), drone_cases[0], camera="wide", img_size=img_size), 0),
        (*pixel_to_world((960, 520), drone_cases[0], camera="wide", img_size=img_size), 5),
    ]
    speed_m_s = calculate_velocity(
        world_history,
        drone_speed=drone_cases[0]["horizontalSpeed"],
        fps=DEFAULT_FPS,
        min_time_span=0.0,  # demo 仅 2 点 5 帧跨度，关闭时间门限
    )
    print("\n=== 速度计算 ===")
    print(f"world_xyt_history={world_history}")
    print(f"speed={speed_m_s:.3f} m/s, {abs(speed_m_s) * 3.6:.3f} km/h")


if __name__ == "__main__":
    run_demo()
