"""
端到端演示（本地模拟，不依赖 GPU）：
  模拟遥测 → 像素 → pixel_to_world → 经纬度 → 写入 Event 表 → 读回

运行：python tools/locate_e2e_demo.py
（会往 events 表写一条 session_id='mock_e2e' 的记录，可手动删除）

放在 tools/ 而不是 vp/ 的原因：这个脚本要用后端的数据库模块，
留在 vp 里会让 vp 包反向依赖 backend，破坏分层。
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from vp.locate.mock_telemetry import MockDroneTelemetry
from vp.locate.geodetic import world_to_geo
from vp.utils.coord_transform_m4td import pixel_to_world


def main():
    # 1) 本地模拟遥测（dock 在上海某处，飞机悬停在 dock 正上方 30m，朝东飞，相机下俯 45°）
    mock = MockDroneTelemetry(
        dock_lat=31.2304, dock_lon=121.4737, dock_alt=150.0,
        flight_alt=30.0, heading_deg=90.0, pitch_deg=-45.0,
        total_zoom=5.0, height_bias=50.0,
    )
    drone_info = mock.drone_info_at(t=0.0)
    print("1) drone_info =", json.dumps(drone_info, ensure_ascii=False))

    # 2) 画面中心像素 → 世界坐标 → 经纬度
    pixel = (960, 540)
    world_xy = pixel_to_world(pixel, drone_info, total_zoom=5.0,
                              img_size=(1920, 1080), height_bias=50.0)
    print("2) pixel", pixel, "→ world_xy =", [round(v, 3) for v in world_xy])

    geo = world_to_geo(world_xy, drone_info, height_bias=50.0)
    print("3) geo =", json.dumps(geo, ensure_ascii=False))

    # 3) 写入 Event 表（模拟 snapshot._record_event_to_db 的落库路径）
    from backend.db import Event, SessionLocal
    e = Event(
        session_id="mock_e2e",
        trigger_id="e2e-1",
        category="muck",
        det_confidence=0.8,
        attributes={"demo": True},
        lat=geo["lat"], lon=geo["lon"], alt_m=geo["alt_m"],
        h_acc_m=geo["h_acc_m"], v_acc_m=geo["v_acc_m"],
    )
    db = SessionLocal()
    try:
        db.add(e)
        db.commit()
        row_id = e.id
    finally:
        db.close()

    db = SessionLocal()
    try:
        row = db.get(Event, row_id)
        print("4) DB 读回: id=%s lat=%s lon=%s alt_m=%s h_acc_m=%s v_acc_m=%s" % (
            row.id, row.lat, row.lon, row.alt_m, row.h_acc_m, row.v_acc_m))
    finally:
        db.close()
    print("\n完成。测试行: session_id='mock_e2e'（需要时: DELETE FROM events WHERE session_id='mock_e2e'）")


if __name__ == "__main__":
    main()
