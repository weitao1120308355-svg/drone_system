# 地理定位（经纬度）

无人机巡检事件 → WGS84 经纬度。链路：

```
像素 (u,v) ──pixel_to_world──> 世界坐标 (Xw,Yw, ENU@飞机正下方) ──world_to_geo──> lat/lon/alt ±精度
            (coord_transform_m4td.py)                    (vp/locate/geodetic.py)
```

## 关键约定

世界坐标系（由 `pixel_to_world` 定义）：
- 原点 = **无人机当前正下方**的地面点
- Xw = 航向右侧，Yw = 机头前方

因此经纬度换算**每帧遥测必须额外提供**（老遥测里没有这 4 个字段）：

| drone_info 字段 | 含义 | 真实来源 |
| --- | --- | --- |
| `lat` / `lon` | 无人机 WGS84 位置 | DJI 云 API / Dock SDK 位置推送 |
| `alt` | 无人机海拔 (MSL, m) | 同上 |
| `heading` | 航向角（0=北，顺时针） | DJI 云 API 姿态推送 |

缺任一字段 → `world_to_geo` 返回 None → 现有链路静默跳过（线上行为不变）。

> **海拔假设**：`alt_m = alt − (relativeAltitude + height_bias)`，即假设
> `relativeAltitude` 是**相对 dock** 的高度。接真机前需核对 DJI 云 API 中该字段
> 的定义；若线上它其实是相对地面高度，所有 alt_m 会整体偏 `height_bias`。
> 经纬度不受此假设影响。

## 本地模拟（无真机）

巡检视频是真实素材（画面在动、无人机在飞），只是缺 GPS 遥测。
mock 按匀速直线轨迹模拟：t=0 在 dock 正上方，之后沿 heading 以 speed_mps 平飞，
**帧循环每帧按 frame_idx/fps 刷新** lat/lon（vision_model.post_process_thread 调
`update_frame`），所以飞行速度和画面节奏是自洽的。

```python
from vp.locate.mock_telemetry import MockDroneTelemetry, install

mock = MockDroneTelemetry(
    dock_lat=31.2304, dock_lon=121.4737, dock_alt=150.0,  # dock 位置
    flight_alt=30.0,   # 相对 dock 高度
    speed_mps=5.0,     # 匀速平飞速度 (m/s)；0 = 悬停
    heading_deg=90.0, pitch_deg=-45.0, total_zoom=5.0,
    height_bias=50.0,  # dock 高于监测路面 50m
)
# 一次性注入 + 注册：之后帧循环自动逐帧刷新，下游代码零修改
install(stream_service, client_id, mock)
```

- Socket.IO `drone_info` 收到有效的 `lat` 和 `lon` 后停止本轮模拟，使用真机位置
- 真机位置和模拟位置通过 `drone_position` 推送到当前巡检连接，实时巡检地图用它跟随无人机
- `mock.apply(stream_service, client_id)` 保留为一次性注入（不逐帧刷新）
- 环境变量一键注入：`VP_MOCK_TELEMETRY` = JSON 文件路径或内联 JSON
  （参数见 `mock_example.json`），起流时自动 install

## 闭环自检（不依赖 GPU）

```
python -m vp.locate.selftest
```

原理：已知真值目标（天底点东 40m 北 25m）→ 反解像素 → 走真实正向链路 → 对比。
9 组 (zoom 1/5/7 × pitch -30/-45/-60 × heading 0/90/270)，全过即链路正确。

## 数据落库

- Event 表新增 5 列：`lat / lon / alt_m / h_acc_m / v_acc_m`
- 旧库执行一次迁移：`python -m vp.db.migrate_geo`
- 写入点：`vp/processors/snapshot.py::_record_event_to_db`（事件完成时）

## 精度

一阶误差传播（默认：焦距 ±2%、俯仰 ±0.5°、高度 ±1m，均可通过
`GeoAccuracy` 参数收紧）：

```
h_acc = sqrt( (d·σ_f)² + (d·σ_pitch)² + σ_H² )   d = 距天底点水平距离
v_acc = σ_H
```

每条事件必带精度字段；GIS 端建议按 h_acc 画误差圈。
