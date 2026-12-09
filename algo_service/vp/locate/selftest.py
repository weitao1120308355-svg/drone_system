"""
闭环自检：验证 像素 → pixel_to_world → 经纬度 整条链路的正确性。

方法（不依赖 GPU / torch，只用 numpy+math）：
  1. 给定 dock 位置、飞机姿态、地面真值目标点（dock 天底点以东 dE、以北 dN）
  2. 用与 pixel_to_world 完全相同的内参，反解出该目标"应该出现"的像素 (u, v)
  3. 再走正向链路 pixel_to_world → world_to_geo → 经纬度 → 换算回 ENU 偏移
  4. 对比真值偏移，报告误差

预期：误差 < 0.05 m（只剩 m/deg 线性近似的舍入量级）。
运行：python -m vp.locate.selftest
"""

import math

from vp.utils.coord_transform_m4td import (
    DEFAULT_IMG_SIZE,
    pixel_to_world,
    get_calibrated_focal,
)
from vp.locate.geodetic import world_to_geo, geo_to_enu_m


def expected_pixel(xw: float, yw: float, H: float, fx: float, fy: float,
                   cx: float, cy: float, pitch_deg: float):
    """
    正向模型求逆：世界点 (xw, yw, 地面 H) → 像素。与 pixel_to_world 同方程组严格求逆。

    pixel_to_world 的正向方程组（p=pitch, x_n/y_n 为像素射线分量）：
      xw·ray_down = x_n·H
      yw·ray_down = (cos p + y_n·sin p)·H
      ray_down    = -sin p + y_n·cos p
    联立解出：
      denom = yw·cos p - H·sin p
      x_n   = xw / denom
      y_n   = (H·cos p + yw·sin p) / denom
    """
    p = math.radians(pitch_deg)
    c, s = math.cos(p), math.sin(p)
    denom = yw * c - H * s
    if abs(denom) < 1e-9:
        raise ValueError("射线与成像面平行/朝后，无解")
    x_n = xw / denom
    y_n = (H * c + yw * s) / denom
    return fx * x_n + cx, fy * y_n + cy


def run_one(dock_lat: float, dock_lon: float, dock_alt: float,
            H_to_ground: float, rel_alt: float, height_bias: float,
            pitch: float, zoom: float, heading: float,
            d_east: float, d_north: float,
            verbose: bool = False):
    img_size = DEFAULT_IMG_SIZE
    fx, fy, cx, cy = get_calibrated_focal(zoom, img_size)
    if fx is None:
        raise ValueError(f"zoom={zoom} 不在标定档位 (1/2/3/4/5/6/7/8/9/10)")

    # 飞机在 t=0：dock 正上方 H_to_ground - height_bias 高度处（相对 dock）
    # 天底点 = dock 地面投影；真值目标 = 天底点 + (d_east, d_north)
    # 机体系偏移（天底点为原点）：
    h = math.radians(heading)
    xw = d_east * math.cos(h) - d_north * math.sin(h)
    yw = d_east * math.sin(h) + d_north * math.cos(h)

    # 真值经纬度（天底点 = dock 的地面位置，此处取 dock 经纬度为参考点）
    true_lat, true_lon = dock_lat, dock_lon
    # 真值 ENU 偏移（相对 dock 参考点）即 (d_east, d_north)

    u, v = expected_pixel(xw, yw, H_to_ground, fx, fy, cx, cy, pitch)

    drone_info = {
        "pitchAngle": pitch, "gPitch": 0.0,
        "relativeAltitude": rel_alt, "horizontalSpeed": 0.0,
        "zoom": zoom, "totalZoom": zoom,
        "lat": dock_lat, "lon": dock_lon,
        "alt": dock_alt + rel_alt, "heading": heading,
    }

    world_xy = pixel_to_world((u, v), drone_info, total_zoom=zoom, img_size=img_size,
                              height_bias=height_bias)
    if world_xy is None:
        return {"ok": False, "error": "pixel_to_world 返回 None（射线未打到地面）"}

    # 机体系 world → ENU（相对 dock 参考点，飞机在 dock 正上方，原点重合）
    hh = math.radians(heading)
    rec_east = world_xy[0] * math.cos(hh) + world_xy[1] * math.sin(hh)
    rec_north = -world_xy[0] * math.sin(hh) + world_xy[1] * math.cos(hh)

    err = math.hypot(rec_east - d_east, rec_north - d_north)
    res = {
        "ok": err < 0.05,
        "zoom": zoom, "pitch": pitch, "heading": heading,
        "H": H_to_ground, "d_true": (round(d_east, 3), round(d_north, 3)),
        "d_rec": (round(rec_east, 3), round(rec_north, 3)),
        "err_m": round(err, 4),
    }
    if verbose:
        geo = world_to_geo(world_xy, drone_info, height_bias=height_bias)
        # geo 与真值经纬度的偏差（米）
        glat, glon = geo["lat"], geo["lon"]
        # 真值经纬度 = dock + (d_east, d_north)
        mlat = 111_132.0
        mlon = 111_412.0 * math.cos(math.radians(dock_lat))
        true_glat = dock_lat + d_north / mlat
        true_glon = dock_lon + d_east / mlon
        geo_err = math.hypot((glat - true_glat) * mlat, (glon - true_glon) * mlon)
        res["geo_err_m"] = round(geo_err, 4)
        res["h_acc_m_reported"] = geo["h_acc_m"]
        res["alt_m_reported"] = geo["alt_m"]
    return res


def main():
    dock = (31.2304, 121.4737, 150.0)  # 示例：上海某 dock，海拔 150m
    height_bias = 50.0                 # dock 高于路面 50m
    rel_alt = 30.0                     # 飞机相对 dock 30m → 到路面 H = 80m
    H = rel_alt + height_bias
    d_east, d_north = 40.0, 25.0       # 真值目标：天底点以东 40m、以北 25m

    print("=== 闭环自检: 像素→pixel_to_world→经纬度 ===")
    print(f"dock=({dock[0]}, {dock[1]}) H={H}m target=(E{d_east}, N{d_north})m\n")

    cases = []
    for zoom in (1.0, 5.0, 7.0):
        for pitch in (-30.0, -45.0, -60.0):
            for heading in (0.0, 90.0, 270.0):
                cases.append(run_one(*dock, H, rel_alt, height_bias,
                                     pitch, zoom, heading, d_east, d_north))
    bad = [c for c in cases if not c["ok"]]
    for c in cases:
        mark = "OK " if c["ok"] else "FAIL"
        print(f"  {mark} zoom={c['zoom']:>4} pitch={c['pitch']:>5} heading={c['heading']:>5} "
              f"true={c['d_true']} rec={c['d_rec']} err={c['err_m']}m")

    print(f"\n{len(cases) - len(bad)}/{len(cases)} 通过 (阈值 0.05m)")

    # 固定航向断言：上面的用例循环用「同一组旋转公式」做正逆换算，只能证明
    # pixel_to_world 与其解析逆自洽，证明不了 机体系→ENU 旋转方向本身是对的
    # （公式整体反号，循环照样全绿）。这里用已知真值把四个方向钉死：
    from vp.locate.geodetic import _meters_per_degree
    mlat_e, mlon_e = _meters_per_degree(dock[0])
    rot_cases = [
        ((1.0, 0.0), 0.0, 1.0, 0.0),     # 机体 +right, 航向 0°(北)   → 正东 +1m
        ((0.0, 1.0), 0.0, 0.0, 1.0),     # 机体 +forward, 航向 0°(北) → 正北 +1m
        ((0.0, 1.0), 90.0, 1.0, 0.0),    # 机体 +forward, 航向 90°(东)→ 正东 +1m
        ((1.0, 0.0), 90.0, 0.0, -1.0),   # 机体 +right, 航向 90°(东)  → 正南 +1m
        ((1.0, 0.0), 270.0, 0.0, 1.0),   # 机体 +right, 航向 270°(西) → 正北 +1m
        ((0.0, 1.0), 180.0, 0.0, -1.0),  # 机体 +forward, 航向 180°(南)→ 正南 +1m
    ]
    for world_xy, heading, d_east, d_north in rot_cases:
        g = world_to_geo(world_xy, {"lat": dock[0], "lon": dock[1], "heading": heading})
        err = math.hypot((g["lat"] - (dock[0] + d_north / mlat_e)) * mlat_e,
                         (g["lon"] - (dock[1] + d_east / mlon_e)) * mlon_e)
        assert err < 0.01, f"航向旋转错误: heading={heading} world={world_xy} err={err}m"
    print(f"航向旋转固定断言 {len(rot_cases)}/{len(rot_cases)} 通过（东/北/西/南 方向已锁死）")

    # 精度估计合理性抽查
    v = run_one(*dock, H, rel_alt, height_bias, -45.0, 7.0, 90.0, d_east, d_north, verbose=True)
    if v.get("ok"):
        true_alt = dock[2] - height_bias  # 地面海拔 = dock 海拔 - dock 高于路面的高差
        print(f"\n精度抽查: geo_err(实际)={v['geo_err_m']}m  h_acc(报告)={v['h_acc_m_reported']}m  "
              f"alt(报告)={v['alt_m_reported']}m  alt(真值)={true_alt}m")
        print("  h_acc 应 >= 实际误差（默认 sigma 保守偏大）")
        assert abs(v['alt_m_reported'] - true_alt) < 0.01, "alt 不符"
    if bad:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
