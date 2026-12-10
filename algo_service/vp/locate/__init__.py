"""地理定位模块：世界坐标 (ENU@飞机当前位置) → WGS84 经纬度。

- geodetic.py:   核心转换 + 精度估计
- telemetry.py:  接收后端推来的遥测，合并进 active_streams
- selftest.py:   闭环自检（解析真值 → 像素 → pixel_to_world → 经纬度 → 对比）

位置模拟不在算法侧：后端没有真机时自己生成遥测（backend/streaming/mock_telemetry.py），
算法只负责把拿到的 lat/lon/heading 换算成目标经纬度。
"""
