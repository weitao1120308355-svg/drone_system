"""
世界坐标 (Xw, Yw) → WGS84 经纬度。

坐标系约定（与 vp/utils/coord_transform_m4td.py 的 pixel_to_world 完全一致）：
  - 原点 = 无人机当前正下方的地面点
  - Xw = 航向右侧（米）
  - Yw = 机头前方（米）

因此转换每帧遥测必须额外提供 3 个字段（老遥测里没有，本地用 mock_telemetry 模拟）：
  drone_info["lat"]     无人机纬度 (WGS84, 度)
  drone_info["lon"]     无人机经度 (WGS84, 度)
  drone_info["alt"]     无人机海拔 (MSL, 米)      可选；缺省时经纬度仍可用，alt_m 为 None
  drone_info["heading"] 航向角 (度, 0=正北, 顺时针为正, 即朝东=90)

真实数据来源：DJI 云 API / Dock SDK 逐帧推送的位置+姿态。
本地模拟来源：vp/locate/mock_telemetry.py
"""

import math
from dataclasses import dataclass
from typing import Mapping, Optional, Sequence

# WGS84
_A = 6378137.0                 # 长半轴 (m)
_E2 = 0.00669437999014         # 第一偏心率平方


@dataclass
class GeoAccuracy:
    """精度估计输入（一阶误差传播，全部可配，默认值保守偏大）。"""
    sigma_f_rel: float = 0.02   # 焦距相对不确定度（实测查表档 ~1-2%，DFOV fallback 2-4%）
    sigma_pitch_deg: float = 0.5  # 俯仰角误差（度）
    sigma_H_m: float = 1.0      # 映射高度不确定度（米，GPS/气压高度 + height_bias 取值误差）


_DEFAULT_ACC = GeoAccuracy()


def _meters_per_degree(lat_deg: float):
    """该纬度处 1° 纬度 / 1° 经度对应的米数（WGS84 子午圈/首圈曲率半径）。"""
    phi = math.radians(lat_deg)
    s2 = math.sin(phi) ** 2
    n = _A / math.sqrt(1.0 - _E2 * s2)
    m_per_deg_lat = (n * (1.0 - _E2)) * math.pi / 180.0
    m_per_deg_lon = n * math.cos(phi) * math.pi / 180.0
    return m_per_deg_lat, m_per_deg_lon


def geo_to_enu_m(lat: float, lon: float,
                 lat0: float, lon0: float) -> tuple:
    """(lat, lon) 相对参考点 (lat0, lon0) 的 ENU 偏移（米）。小区域线性近似，km 内误差 <0.05%。"""
    mlat, mlon = _meters_per_degree(lat0)
    d_east = (lon - lon0) * mlon
    d_north = (lat - lat0) * mlat
    return d_east, d_north


def world_to_geo(
    world_xy: Sequence[float],
    drone_info: Mapping[str, object],
    height_bias: float = 0.0,
    accuracy: Optional[GeoAccuracy] = None,
) -> Optional[dict]:
    """
    pixel_to_world 的输出 (Xw, Yw) → WGS84。

    返回 dict（键即事件契约 localization.geo 的字段）：
      lat / lon / alt_m / h_acc_m / v_acc_m / crs / method / world_xy
    遥测缺 lat/lon/heading 时返回 None（调用方静默跳过，不影响现有链路）。
    """
    if world_xy is None:
        return None
    try:
        lat = float(drone_info["lat"])
        lon = float(drone_info["lon"])
        heading = float(drone_info["heading"])
    except (KeyError, TypeError, ValueError):
        return None

    xw, yw = float(world_xy[0]), float(world_xy[1])
    h = math.radians(heading)
    cos_h, sin_h = math.cos(h), math.sin(h)

    # 飞机机体系 (右, 前) → ENU (东, 北)
    d_east = xw * cos_h + yw * sin_h
    d_north = -xw * sin_h + yw * cos_h

    mlat, mlon = _meters_per_degree(lat)
    out_lat = lat + d_north / mlat
    out_lon = lon + d_east / mlon

    # 地面海拔 = 无人机海拔 - (相对高度 + height_bias)
    alt_m = None
    if drone_info.get("alt") is not None:
        try:
            drone_alt = float(drone_info["alt"])
            rel_alt = float(drone_info.get("relativeAltitude", 0.0) or 0.0)
            alt_m = drone_alt - (rel_alt + height_bias)
        except (TypeError, ValueError):
            alt_m = None

    # 精度（一阶）：距天底点的水平距离 d 是主误差放大项
    acc = accuracy or _DEFAULT_ACC
    d = math.hypot(xw, yw)
    h_acc = math.sqrt(
        (d * acc.sigma_f_rel) ** 2
        + (d * math.radians(acc.sigma_pitch_deg)) ** 2
        + acc.sigma_H_m ** 2
    )
    v_acc = acc.sigma_H_m

    return {
        "lat": round(out_lat, 8),
        "lon": round(out_lon, 8),
        "alt_m": round(alt_m, 2) if alt_m is not None else None,
        "h_acc_m": round(h_acc, 2),
        "v_acc_m": round(v_acc, 2),
        "crs": "WGS84",
        "method": "world(ENU@drone) + heading -> e2n(linear)",
        "world_xy": [round(xw, 3), round(yw, 3)],
    }
