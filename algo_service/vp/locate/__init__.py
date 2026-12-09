"""
地理定位模块：世界坐标 (ENU@飞机当前位置) → WGS84 经纬度。

- geodetic.py:       核心转换 + 精度估计
- mock_telemetry.py: 本地模拟遥测（模拟视频时往 drone_info 注入位置/航向）
- selftest.py:       闭环自检（解析真值 → 像素 → pixel_to_world → 经纬度 → 对比）
"""
