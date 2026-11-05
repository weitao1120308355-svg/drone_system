# 接口文档（REST API + Socket.IO 事件协议）

> 项目：Two_circle_decoupled（无人机视频流视觉处理服务）
> 更新日期：2026-11-05
> 对应代码：`vp/web/routes.py`（路由）、`vp/web/app_factory.py`（应用工厂）、`vp/streaming/service.py`（流调度）、`vp/io/async_stream_encoder.py`（推流/事件帧）、`frontend/`（前端页面与逻辑）

## 1. 总览

本服务是一个 **Flask + Socket.IO** 单体服务，对前端暴露两条通信通道：

| 通道 | 用途 | 特点 |
| --- | --- | --- |
| **REST（HTTP GET）** | 页面、快照文件、会话/事件数据 | 一问一答，适合"拉取数据" |
| **Socket.IO（WebSocket）** | 开始/停止流、推送实时帧与元数据、状态通知 | 长连接、服务端主动推送 |

基础约定：

- **Base URL**：`http://<服务器IP>:<端口>`，默认端口 `80`（环境变量 `VP_PORT`）。内置前端与后端同源部署，`io()` 自动用页面地址，改端口无需动前端；前端独立部署时再显式传后端地址
- **认证**：无（内网使用，勿直接暴露公网）
- **跨域**：CORS 全开（`cors_allowed_origins="*"`）
- **数据格式**：`/api/*` 返回 JSON；页面路由返回 HTML；快照路由返回文件
- **时区/时间**：时间戳为服务端本地时间，格式 `YYYY-MM-DD_HH-MM-SS-mmmm`

## 2. 通用约定

### 2.1 HTTP 状态码

| 状态码 | 含义 | 本项目出现场景 |
| --- | --- | --- |
| `200` | 成功 | 所有正常响应 |
| `404` | 资源不存在 | 会话不存在、快照文件不存在 |

404 响应体为 JSON：`{"error": "Session not found"}`。

### 2.2 业务术语

| 术语 | 含义 | 对应磁盘结构 |
| --- | --- | --- |
| 会话（session） | 一次巡检任务 | `snapshots/<session_id>/` |
| 事件（event） | 巡检中一次目标触发 | `snapshots/<session_id>/itemsID_<ID>-<时间戳>-<类别>/` |

### 2.3 前后端分离

前端是纯静态站，全部在 `frontend/`，后端不渲染页面；两者只通过本文档的 REST + Socket.IO 接口通信。

```
frontend/
├── index.html        主监控页（视频流 + 快照列表），本页样式内联
├── snapshots.html    事件快照页（模态框版），本页样式内联
├── qa.html           数据问答页，本页样式内联
├── js/
│   ├── index.js      主页逻辑：Socket.IO 连接、帧渲染、开始/停止流、快照列表
│   ├── snapshots.js  快照页逻辑：会话列表、详情模态框、自适应轮询
│   └── qa.js         问答页逻辑：提问、历史
└── lib/
    └── socket.io.min.js   Socket.IO 客户端（前端自带，不依赖后端版本）
```

后端把 `frontend/` 挂在站点根路径（`static_url_path=''`）：`/` → `index.html`、`/snapshots` → `snapshots.html`、`/qa` → `qa.html`；`/js/*`、`/lib/*` 直接取文件。

## 3. REST 接口

### 3.1 打开主监控页

- **方法/路径**：`GET /`
- **作用**：返回主监控页面（左侧实时视频区 + 右侧事件快照区）。
- **响应**：`200`，`Content-Type: text/html`，内容为 `frontend/index.html`。
- **示例**：浏览器直接访问 `http://192.168.1.220/`。
- **代码**：`routes.py` → `home()`。

### 3.2 打开快照浏览页

- **方法/路径**：`GET /snapshots`
- **作用**：返回专门的历史快照浏览页。
- **响应**：`200`，HTML，内容为 `frontend/snapshots.html`。
- **注意**：与 3.3 的 `GET /snapshots/{path}` 是两条不同路由——`/snapshots` 精确匹配返回页面，后面**带路径**才返回文件。
- **代码**：`routes.py` → `snapshots_page()`。

### 3.3 取快照静态文件（图片 / md / txt）

- **方法/路径**：`GET /snapshots/{path}`
- **作用**：返回 `snapshots/` 目录下的具体文件，主要服务于 `<img>` 显示事件截图。
- **路径参数**：

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `path` | string | 是 | `snapshots/` 下的相对路径，可含多级子目录 |

- **响应**：
  - `200`：文件内容，`Content-Type` 按扩展名（`image/jpeg`、`text/plain` 等）。
  - `404`：文件不存在。
- **安全**：`send_from_directory` 自带防目录穿越（`../../` 无法越出 `snapshots/`）。
- **示例**：

```
GET /snapshots/Jy7BA-05UG8wJNykAAAB/itemsID_10309-2026-10-10_14-41-58-419716-trash/1.jpg
```

```html
<img src="/snapshots/Jy7BA-05UG8wJNykAAAB/itemsID_10309-2026-10-10_14-41-58-419716-trash/1.jpg">
```

- **代码**：`routes.py` → `serve_snapshots(path)`。

### 3.4 获取会话列表（目录级，轻量）

- **方法/路径**：`GET /api/snapshots`
- **作用**：返回所有巡检会话及其事件清单（**只列目录名、不读文件内容**，供前端右侧卡片列表渲染，前端每 2 秒轮询一次，因此实现上保持轻量）。
- **请求参数**：无。
- **响应**：`200`，JSON：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `sessions` | array | 会话数组，按 `id` **倒序**（新会话在前） |
| `sessions[].id` | string | 会话 ID（即 `snapshots/` 下的文件夹名） |
| `sessions[].event_count` | int | 该会话的事件数 |
| `sessions[].has_conclusion` | bool | 该会话是否已有总结报告 `conclusion.md` |
| `sessions[].events` | array | 事件数组 |
| `sessions[].events[].id` | string | 目标 ID（事件文件夹名 `itemsID_` 后的第一段） |
| `sessions[].events[].timestamp` | string | 时间戳（文件夹名剩余部分） |
| `sessions[].events[].folder` | string | 事件文件夹名 |
| `sessions[].events[].has_analyze` | bool | 该事件是否已有分析报告 `analyze_results.md` |
| `sessions[].events[].images` | string[] | **固定为** `["1.jpg","2.jpg","3.jpg","4.jpg"]`（占位值，不校验实际存在性，列表页不加载图片） |

- **响应示例**（基于本项目真实数据）：

```json
{
  "sessions": [
    {
      "id": "Jy7BA-05UG8wJNykAAAB",
      "event_count": 132,
      "has_conclusion": false,
      "events": [
        {
          "id": "10309",
          "timestamp": "2026-10-10_14-41-58-419716",
          "folder": "itemsID_10309-2026-10-10_14-41-58-419716-trash",
          "has_analyze": true,
          "images": ["1.jpg", "2.jpg", "3.jpg", "4.jpg"]
        }
      ]
    }
  ]
}
```

- **空数据**：`snapshots/` 目录不存在时返回 `{"sessions": []}`（仍为 200）。
- **curl 示例**：`curl http://127.0.0.1/api/snapshots`
- **代码**：`routes.py` → `api_get_snapshots()`。

### 3.5 获取单会话详情（含 LLM 分析内容）

- **方法/路径**：`GET /api/snapshots/{session_id}`
- **作用**：返回某会话下所有事件的图片路径、LLM 事件分析（HTML）、会话总结（HTML）。这是"重接口"：要读 md 文件并做 Markdown→HTML 转换；前端展开会话后每 500ms 轮询一次。
- **路径参数**：

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `session_id` | string | 是 | 会话 ID，如 `Jy7BA-05UG8wJNykAAAB` |

- **响应**：
  - `200`，JSON：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | string | 会话 ID |
| `events` | array | 事件数组 |
| `events[].folder` | string | 事件文件夹名 |
| `events[].images` | string[] | 实际存在的 `1.jpg`~`4.jpg`，为**相对路径**（无 `/snapshots/` 前缀），前端需自行拼接 |
| `events[].analyze` | string \| null | 事件分析报告（**HTML 片段**）；LLM 未生成/未写完时为 `null` 或内容较短 |
| `conclusion` | string \| null | 会话总结报告（**HTML 片段**）；未生成时为 `null` |

  - `404`：`{"error": "Session not found"}`

- **响应示例**：

```json
{
  "id": "Jy7BA-05UG8wJNykAAAB",
  "conclusion": null,
  "events": [
    {
      "folder": "itemsID_10309-2026-10-10_14-41-58-419716-trash",
      "images": [
        "Jy7BA-05UG8wJNykAAAB/itemsID_10309-2026-10-10_14-41-58-419716-trash/1.jpg",
        "Jy7BA-05UG8wJNykAAAB/itemsID_10309-2026-10-10_14-41-58-419716-trash/2.jpg",
        "Jy7BA-05UG8wJNykAAAB/itemsID_10309-2026-10-10_14-41-58-419716-trash/3.jpg",
        "Jy7BA-05UG8wJNykAAAB/itemsID_10309-2026-10-10_14-41-58-419716-trash/4.jpg"
      ],
      "analyze": "<h3>1. 误检判定</h3><li><strong>判定</strong>: 误检</li>..."
    }
  ]
}
```

- **前端用法**：

```javascript
const res = await fetch('/api/snapshots/' + sessionId);
const data = await res.json();
// 图片：拼前缀
img.src = '/snapshots/' + event.images[0];
// 分析文本：直接注入（后端已转 HTML）
div.innerHTML = event.analyze;
```

- **注意**：`analyze` / `conclusion` 是 HTML 字符串，`innerHTML` 注入有 XSS 面；本项目数据来源为本地 LLM 输出（可信），若将来接入外部数据请先做净化。
- **代码**：`routes.py` → `api_get_session(session_id)`；Markdown 转换在 `vp/llm/markdown.py` → `simple_markdown()`。


### 3.6 数据问答页

- **方法/路径**：`GET /qa`
- **响应**：`200`，HTML，内容为 `frontend/qa.html`。

### 3.7 提问（自然语言 → 条件 → SQL → 回答）

- **方法/路径**：`POST /api/qa`
- **请求**：`{"question": "car 类别有多少误检？"}`
- **响应 200**：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `filters` | object | LLM 解析出的条件（`start`/`end`/`category`/`is_real`/`severity`/`group_by`），经白名单校验 |
| `mode` | string | `detail`（事件明细，≤200 行）或 `aggregate`（分组统计） |
| `total` | int | 满足条件的事件总数 |
| `rows` | array | 明细行或分组统计行 |
| `answer` | string | LLM 依据查到的数据写出的回答 |

- **错误**：空问题 `400 {"error":"请输入问题"}`；LLM 或数据库失败 `500 {"error":"..."}`。
- **代码**：`vp/qa.py` → `handle_question()`；固定 2 次 LLM 调用（翻译条件 + 写回答）。

### 3.8 问答历史

- **方法/路径**：`GET /api/qa/history?limit=50`
- **响应 200**：`{"history": [{question, answer, filters, mode, total, rows, time}, ...]}`，新→旧。

### 3.9 事件列表（数据库版）

- **方法/路径**：`GET /api/events`
- **响应 200**：`{"events": [...]}`，按时间倒序最多 200 条，字段来自 `events` 表（`id`/`timestamp`/`category`/`is_real`/`severity`/`image_path`/`analyze_result` 等）。
- **代码**：`routes.py` → `api_get_events()`。

## 4. Socket.IO 事件协议

### 4.1 连接方式

- 内置前端：`io()` 同源连接（`frontend/lib/socket.io.min.js`）；外部客户端：`io('http://<服务器IP>:<端口>')`
- 服务端：flask-socketio，`async_mode='threading'`，`ping_timeout=20s`，CORS 全开
- 会话标识（room）：`client_id` = Socket.IO 会话 ID（`request.sid`），**所有业务消息都定向发到 `room=client_id`**，多路无人机互不串流
- 心跳：客户端可周期性 `emit('keepalive')`（后端空实现，仅保活）

### 4.2 客户端 → 服务端

| 事件 | 载荷 | 说明 |
| --- | --- | --- |
| `connect` | 无（自动） | 握手成功后后端回发 `connection_status` |
| `start_stream` | 见下表 | 启动一路视频处理 |
| `stop_stream` | `{"jobId": "..."}` | 停止处理，随后回发 `video_finished` |
| `drone_info` | 见下表 | 上报飞行状态，供像素→世界坐标换算 |
| `keepalive` | 任意 | 空实现，仅维持连接 |
| `disconnect` | 无（自动） | 后端停止该路流并清理资源 |

**`start_stream` 载荷**：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `rtsp_url` | string | 否* | RTSP 地址或本地视频路径；未传时回退环境变量 `VP_DEFAULT_VIDEO`，两者都缺则启动失败 |
| `jobId` | string | 否* | 任务 ID，决定输出视频文件名 `video_results/<jobId>.mp4`；未传时文件名为 `None.mp4` |
| `wayName` | string | 否 | 任务名（如 `交安设施巡查变焦-8倍`），末位数字被解析为变焦倍率 |
| `device_id` | string | 否 | 设备 ID，默认 `"001"` |
| `height_bias` | number | 否 | 机库高度偏差，默认 `12` |

\* 前端实际总是传 `jobId` + `rtsp_url`。

**`drone_info` 载荷**：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `horizontalSpeed` | number | 水平飞行速度 |
| `pitchAngle` | number | 飞行器俯仰角 |
| `gPitch` | number | 云台俯仰角 |
| `relativeAltitude` | number | 相对高度 |

> 说明：内置前端页面 `frontend/index.html` 只发 `start_stream` / `stop_stream`；`drone_info` 由外部机务/飞控侧客户端推送。

### 4.3 服务端 → 客户端

| 事件 | 载荷 | 发送时机 | 范围 |
| --- | --- | --- | --- |
| `connection_status` | `{"status":"connected","client_id":"..."}` | `connect` 握手成功 | 广播 |
| `stream_started` | `{"client_id":"..."}` | 受理 `start_stream` | room |
| `stream_prepared` | `{"client_id":"...","rtsp_url":"...","hls_url":"..."}` | 编码器首帧就绪，**仅一次** | room |
| `new_frame` | 见 4.4 | 每处理完一帧 | room |
| `stream_stopping` | `{"client_id":"..."}` | 受理 `stop_stream` | room |
| `video_finished` | `{"client_id":"...","job_id":"...","start_time":"...","task_name":"...","device_id":"..."}` | 流处理结束 | room |
| `connection_closed` | `{"client_id":"..."}` | `disconnect` 前 | room |
| `stream_error` | `{"error":"..."}` | ⚠️ 目前**后端无活跃发送点**（预留事件，前端已写处理逻辑） | — |

### 4.4 `new_frame` 载荷详解

```json
{
  "frame": "<JPEG 二进制字节 | 空>",
  "client_id": "Jy7BA-05UG8wJNykAAAB",
  "frame_seq": 1523,
  "frame_pts_us": 50762710,
  "fps": 12.4,
  "Speed": 3.0,
  "avgSpeed": 1.2,
  "cur_time": "1760000000.123456",
  "items_info": [ { ... } ]
}
```

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `frame` | binary (JPEG) | 事件帧图片；**非事件帧为空字节串**（见 4.6 判定规则） |
| `client_id` | string | 会话 ID |
| `frame_seq` | int | 单调递增帧序号（仅在成功写入编码器后自增，与 RTSP 流物理帧一一对应） |
| `frame_pts_us` | number | 理论播放时刻（微秒）= `frame_seq / fps × 1e6` |
| `fps` | number | 实时编码帧率 |
| `Speed` | number | 飞行器水平速度（来自 `drone_info`） |
| `avgSpeed` | number | 检测到的车辆平均速度 |
| `cur_time` | string | 服务端时间戳（`str(time.time())`） |
| `items_info` | array | 本帧目标列表，见 4.5 |

### 4.5 `items_info[]` 字段

| 字段 | 类型 | 必有 | 说明 |
| --- | --- | --- | --- |
| `class` | string | 是 | 目标类别索引（从 1 起，内部类 id + 1） |
| `id` | string | 是 | 跟踪 ID（ByteTrack `track_id`） |
| `class_name` | string | 是 | 类别英文名，如 `car` / `trash` / `Road cracks` |
| `conf` | string | 是 | 置信度（字符串） |
| `p_location_xy` | [string, string] | 是 | 像素坐标 `[x, H-y]`（y 已转为底部原点） |
| `p_w` / `p_h` | string | 是 | 目标框宽 / 高（像素） |
| `p_size` | string | 是 | 目标框面积（w×h） |
| `r_location_xy` | [string,string] \| [null,null] | 是 | 世界坐标（像素换算）；换算失败时为 `[null,null]` |
| `loc` | string \| null | 是 | 道路位置状态（`'1'`/`'0'`/`'-1'`/`null`） |
| `velocity` | number | 否 | 目标速度（km/h），仅车辆类且可计算时存在 |
| `plate` | string | 否 | 车牌，仅 OCR 启用且任务名为"交通违停检测"时存在 |

### 4.6 事件帧规则（何时 `frame` 非空）

由 `AsyncStreamEncoder.send_img()` 判定（`vp/io/async_stream_encoder.py`）：

1. 本帧出现以下任一类目标 → 带图：`muck`、`trash`、`garbage truck`、`watering truck`、`cleaner`、`Road cracks`、`Road Marking Anomaly`；
2. 或本帧车辆类目标（`garbage truck` / `watering truck` / `car` / `truck`）数量 ≥ 10 → 带图；
3. 否则 `frame = b''`，仅发送元数据。

即：**视频本体走 RTSP/HLS（MediaMTX），异常事件帧才通过 Socket.IO 推 JPEG**，节省带宽。

## 5. snapshots 目录结构约定

```
snapshots/
└── <session_id>/                                        # 一次巡检任务
    ├── conclusion.md                                    # 会话级总结报告（LLM 生成，可能缺失）
    └── itemsID_<目标ID>-<时间戳>-<类别>/                 # 一个事件
        ├── 1.jpg  2.jpg  3.jpg  4.jpg                    # 事件触发时截取的 4 帧
        ├── analyze_results.md                            # 单事件分析报告（LLM 生成，可能缺失/写入中）
        └── itemsID_<目标ID>-<时间戳>-<类别>.txt          # 事件结构化文本

video_results/
└── <jobId>.mp4                                          # 标注后输出视频

img_for_analyze/
└── <client_id>/                                         # 目标裁剪图（如行人区域）
```

**文件夹名解析**（以 `itemsID_10309-2026-10-10_14-41-58-419716-trash` 为例）：

| 段 | 值 | 说明 |
| --- | --- | --- |
| 前缀 | `itemsID_` | 固定 |
| 目标 ID | `10309` | 跟踪 ID |
| 时间戳 | `2026-10-10_14-41-58-419716` | `YYYY-MM-DD_HH-MM-SS-mmmm` |
| 类别 | `trash` | 触发事件的类别名 |

## 6. 前端调用与轮询策略

| 数据 | 接口 | 频率 | 说明 |
| --- | --- | --- | --- |
| 会话列表 | `GET /api/snapshots` | 每 2s | 页面级轮询，渲染右侧卡片 |
| 会话详情 | `GET /api/snapshots/<id>` | 展开期间每 500ms | 通过比较 `analyze`/`conclusion` 文本**长度是否增长**感知 LLM 流式写入；连续 5 次无增长后降频至 2s |
| 图片 | `GET /snapshots/<path>` | 按需（`<img>` 加载） | 详情接口返回相对路径，前端拼 `/snapshots/` 前缀 |
| 数据问答 | `POST /api/qa` + `GET /api/qa/history` | 按需 | 见 3.7 / 3.8 |

> 为什么用轮询：LLM 分析是**异步慢速**写盘的，前端无法知道完成时刻；"定时重问 + 长度比较"是最简单的变更检测方案。

## 7. 附录

### 7.1 curl 测试示例

```bash
# 会话列表
curl http://127.0.0.1/api/snapshots

# 会话详情
curl http://127.0.0.1/api/snapshots/Jy7BA-05UG8wJNykAAAB

# 下载事件图片（或直接在浏览器打开）
curl -o 1.jpg http://127.0.0.1/snapshots/Jy7BA-05UG8wJNykAAAB/itemsID_10309-2026-10-10_14-41-58-419716-trash/1.jpg
```

### 7.2 环境变量一览

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VP_HOST` | `0.0.0.0` | 监听地址 |
| `VP_PORT` | `80` | 监听端口 |
| `VP_DEFAULT_VIDEO` | 空 | 前端不传 `rtsp_url` 时的默认源 |
| `VP_VIDEO_RESULTS_DIR` | `video_results` | 输出视频目录 |
| `VP_LLM_ENABLE` | `true` | 是否启用 LLM 分析 |
| `VP_OLLAMA_MODEL` | `qwen3.5:9b` | Ollama 模型名 |
| `VP_VIDEO_TRANSFER_ENABLE` | `false` | 是否 SFTP 上传视频 |
| `VP_SFTP_HOST` / `VP_SFTP_PORT` / `VP_SFTP_USERNAME` / `VP_SFTP_PASSWORD` / `VP_SFTP_REMOTE_DIR` | — | SFTP 配置 |
| `MEDIAMTX_RTSP` | `rtsp://192.168.1.220:8554/live` | MediaMTX 推流地址 |
| `VP_RTSP_BACKEND` | `cv2` | 解码后端（`cv2` / `pyav`） |

### 7.3 已知限制 / 注意事项

1. **无认证**：所有接口与 Socket 事件均无鉴权，仅限内网使用，勿直接暴露公网。
2. `GET /api/snapshots` 的 `events[].images` 是**固定写死**的 `["1.jpg".."4.jpg"]`，不校验实际存在；真正"哪些图存在"以详情接口为准。
3. `GET /api/snapshots/<id>` 的 `images` 是**相对路径**（无前导 `/snapshots/`），前端需自行拼接。
4. `analyze` / `conclusion` 为 **HTML 字符串**，前端 `innerHTML` 直接注入——本项目数据来源为本地 LLM 输出（可信）；若未来接入外部数据，必须先做 HTML 净化以防 XSS。
5. `stream_error` 目前**只有前端处理逻辑，后端无发送点**（预留事件）。
6. `SECRET_KEY` 为占位值 `'secret'`，生产环境需更换。
7. 前端 Socket.IO 默认同源连接（`io()`）；前端独立部署到别的机器/域名时，需显式传后端地址。

## 8. 变更日志

| 日期 | 变更 |
| --- | --- |
| 2026-10-19 | 初版：整理 5 个 REST GET 接口 + Socket.IO 事件协议 + 目录结构约定 |
| 2026-11-05 | 前后端分离：`templates/` + `static/` → `frontend/`（纯静态站），页面改静态文件服务；补记问答（3.7/3.8）与事件列表（3.9）接口；Socket.IO 改同源连接 |
