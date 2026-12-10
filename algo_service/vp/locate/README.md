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

| drone_info 字段 | 含义 |
| --- | --- |
| `lat` / `lon` | 无人机 WGS84 位置 |
| `alt` | 无人机海拔 (MSL, m) |
| `heading` | 航向角（0=北，顺时针） |

缺任一字段 → `world_to_geo` 返回 None → 现有链路静默跳过（线上行为不变）。

> **海拔假设**：`alt_m = alt − (relativeAltitude + height_bias)`，即假设
> `relativeAltitude` 是**相对 dock** 的高度。接真机前需核对 DJI 云 API 中该字段
> 的定义；若线上它其实是相对地面高度，所有 alt_m 会整体偏 `height_bias`。
> 经纬度不受此假设影响。

## 遥测来源

算法只接收、不生成：

- 后端通过 `POST /v1/streams/{job_id}/telemetry` 推来 lat/lon/alt/heading
- `vp/locate/telemetry.py` 的 `apply_real_telemetry()` 合并进 `active_streams`
- 没有真机时，后端自己生成模拟遥测（`backend/streaming/mock_telemetry.py`），
  走与真实遥测完全相同的链路，算法侧零改动

算法不落库：经纬度随帧消息发给后端，由后端写 Event 表。

## 精度

一阶误差传播（默认：焦距 ±2%、俯仰 ±0.5°、高度 ±1m，均可通过
`GeoAccuracy` 参数收紧）：

```
h_acc = sqrt( (d·σ_f)² + (d·σ_pitch)² + σ_H² )   d = 距天底点水平距离
v_acc = σ_H
```

每条事件必带精度字段；GIS 端建议按 h_acc 画误差圈。
