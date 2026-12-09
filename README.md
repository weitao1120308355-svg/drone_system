# Two Circle Vibecoding Spilt

无人机/视频流视觉处理系统，由两个独立进程组成：

- **算法服务**（`algo_main.py`，FastAPI，端口 8000）：拉无人机 RTSP，跑 YOLO 检测、ByteTrack 跟踪、可选分割与 OCR，推流到 MediaMTX，并逐帧把目标信息通过 WebSocket 交给后端。
- **后端服务**（`backend_main.py`，Flask + Socket.IO，端口 8080）：判定事件、抓图落盘、写数据库、录像、对前端提供页面与接口，巡检结束后调用 VLM 生成分析。

两者通过 HTTP（控制面）与 WebSocket（帧数据面）通信，画面经 MediaMTX 中转。数据库与磁盘图片只由后端接触，算法服务不写库。

> 旧单体的 `vp_main.py`、`vp/web/` 已于 2026-12-09 删除，业务逻辑全部迁入 `backend_service/backend/`。

## 功能概览

- Web 页面实时预览处理后的视频（HLS 直连 MediaMTX，不经后端）
- Socket.IO 控制开始/停止巡检
- YOLO 目标检测 + ByteTrack 跟踪，可选分割与 OCR
- 事件判定与截图保存到 `snapshots/`
- 处理后视频保存到 `video_results/`
- 基于本地 Ollama VLM 的事件分析与巡检总结
- 历史事件管理、巡检任务区间、历史数据问答

## 进程与端口

| 组件 | 端口 | 说明 |
| --- | --- | --- |
| MediaMTX | 8554 / 8888 | RTSP 推流入口 / HLS 播放出口 |
| 算法服务 | 8000 | FastAPI，接口文档 `/docs`，需 `X-API-Key` |
| 后端服务 | 8080 | 页面 + REST + Socket.IO，同时托管 `frontend/` |

启动顺序固定：**MediaMTX → 算法服务 → 后端服务**。后端不推理也不推流，只拉算法已经推到 MediaMTX 的流；缺任何一环，事件截图和录像都没有画面。

## 仓库内容说明

本仓库主要保存代码、模板、前端页面和配置。下面这些内容默认不进入 Git：

- `runs/`：YOLO 训练输出和检测模型权重
- `model_bin/`：模型文件
- `LLM_vedio/`、`video_bin/`：本地视频素材
- `video_results/`：运行生成的视频结果
- `snapshots/`、`img_for_analyze/`：运行生成的快照/分析图片
- `*.pt`、`*.onnx`、`*.engine`、`*.mp4` 等大文件
- 日志、`__pycache__`、本地 IDE 配置

原因：GitHub 普通 Git 仓库有单文件 100MB 限制，模型和视频产物应该通过网盘、对象存储、Git LFS 或内部制品库单独分发。

## 环境要求

- Python 3.10（当前实测 3.10.19，conda 环境 `minimind`）
- NVIDIA GPU + CUDA 环境（强烈建议；TensorRT `.engine` 模型通常依赖生成它时匹配的 CUDA/TensorRT 环境）
- FFmpeg（后端抓图与录像要用，需在 PATH 或通过 `BE_FFMPEG_BIN` 指定）
- MediaMTX（本地联调可用 `VP_MEDIAMTX_AUTOSTART=1` 自动拉起）
- Ollama，用于事件图片分析，默认模型 `qwen3.5:9b`

两个服务各有自己的依赖清单，后端**不需要** torch / ultralytics / paddleocr：

```bash
conda activate minimind

# 算法服务（FastAPI + 推理 + 推流）
pip install -r algo_service/requirements.txt

# 后端服务（Flask + 截图 + 数据库）
pip install -r backend_service/requirements.txt
```

两个服务当前共用同一个 conda 环境；要分机器部署时，各装各的清单即可。

如果启用 OCR，还需要：

```bash
pip install paddleocr
# 或按实际需要安装 hyperlpr
```

> 注意：`torch`、`ultralytics`、`paddleocr` 是否需要 CUDA 版，请按部署机器的 CUDA/驱动版本安装。不要盲目复制 CPU 版依赖到生产 GPU 机器。

## 拉取代码

```bash
git clone https://github.com/weitao1120308355-svg/Two_circle_vibecoding_spilt.git
cd Two_circle_vibecoding_spilt
```

## 准备模型和运行目录

至少需要准备检测模型：

```text
runs/detect/train61/weights/best_batch8.engine
```

如果启用分割，还需要：

```text
model_bin/best-seg.engine
```

创建运行输出目录：

```bash
mkdir -p video_results snapshots img_for_analyze
```

Windows PowerShell：

```powershell
New-Item -ItemType Directory -Force video_results,snapshots,img_for_analyze
```

## 配置环境变量

变量分成两组，不要混用：`ALGO_*` 只给算法服务，`BE_*` 只给后端服务。**`ALGO_API_KEY` 与 `BE_ALGO_API_KEY` 必须相同**，否则起流会返回 401。

使用 `start.local.ps1` 启动时这些都已配好（算法 key 默认 `devkey`），只需按现场情况改脚本里的 IP、模型路径等。

### 算法服务（`ALGO_*`）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ALGO_HOST` | `0.0.0.0` | 监听地址 |
| `ALGO_PORT` | `8000` | 监听端口 |
| `ALGO_API_KEY` | 无（**必填**） | 请求头 `X-API-Key`；为空时拒绝所有请求，不会退化为无鉴权 |
| `RTSP_PUSH_BASE` | 无（**必填**） | 推流基地址，如 `rtsp://127.0.0.1:8554/live`，实际推 `.../live/{job_id}/{device_id}` |
| `VIDEO_ENCODER` | `h264_nvenc` | FFmpeg 编码器 |
| `STREAM_FPS` | `30` | 推流帧率 |
| `VP_WORKER_PROCS` | `4` | 推理 worker 进程数；本地建议 `1`，进程内联启动更快 |
| `VP_MAX_STREAMS` | `8` | 最大并发流数，显存不足会返回 503 `NO_CAPACITY` |
| `VP_DETECT_MODEL` | `runs\detect\train61\weights\best_batch8.engine` | YOLO 检测模型路径 |
| `VP_SEG_MODEL` | `model_bin/best-seg.engine` | YOLO 分割模型路径 |
| `VP_OLLAMA_MODEL` | `qwen3.5:9b` | Ollama 模型名（`/v1/analyze` 使用） |
| `VP_LLM_ENABLE` | `true` | `false` 时后端不判事件，只出画面和录像 |

### 后端服务（`BE_*`）

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `BE_HOST` | `0.0.0.0` | 监听地址 |
| `BE_PORT` | `8080` | 监听端口，前端与接口同源 |
| `BE_ALGO_URL` | `http://127.0.0.1:8000` | 算法服务地址，结尾不加斜杠 |
| `BE_ALGO_API_KEY` | 无（**必填**） | 必须与 `ALGO_API_KEY` 一致 |
| `BE_MEDIAMTX_RTSP` | `rtsp://127.0.0.1:8554/live` | 推流基地址，用来拼 publish 地址 |
| `BE_MEDIAMTX_HLS_PORT` | `8888` | 浏览器播 HLS 的端口 |
| `BE_HLS_PUBLIC_HOST` | 空 | 浏览器看到的主机名与后端不同时才填 |
| `BE_DB_PATH` | `vp_data.db` | SQLite 数据库文件 |
| `BE_SNAPSHOT_DIR` | `snapshots` | 事件截图目录，**不能随便改**：数据库回填按 `snapshots/` 前缀匹配，改了会找不到行 |
| `BE_VIDEO_DIR` | `video_results` | 录像输出目录 |
| `BE_FFMPEG_BIN` | 空 | 指定 ffmpeg 路径，空则从 PATH 取 |
| `BE_GRAB_TIMEOUT_S` | `10` | 抓图器等流出现的最长时间 |
| `BE_GRAB_BUFFER_FRAMES` | `60` | 环形缓冲帧数，30fps 约 2 秒 |

### Windows / PowerShell 示例

```powershell
# 算法服务
$env:ALGO_API_KEY = "devkey"
$env:RTSP_PUSH_BASE = "rtsp://127.0.0.1:8554/live"
$env:VP_DETECT_MODEL = "runs\detect\train61\weights\best_batch8.engine"

# 后端服务
$env:BE_ALGO_API_KEY = "devkey"
$env:BE_ALGO_URL = "http://127.0.0.1:8000"
```

### Linux / macOS 示例

```bash
export ALGO_API_KEY='devkey'
export RTSP_PUSH_BASE='rtsp://127.0.0.1:8554/live'
export VP_DETECT_MODEL='runs/detect/train61/weights/best_batch8.engine'

export BE_ALGO_API_KEY='devkey'
export BE_ALGO_URL='http://127.0.0.1:8000'
```

## 准备 Ollama

安装并启动 Ollama 后，拉取模型：

```bash
ollama pull qwen3.5:9b
```

如果使用其他模型：

```bash
export VP_OLLAMA_MODEL='你的模型名'
```

Windows PowerShell：

```powershell
$env:VP_OLLAMA_MODEL = "你的模型名"
```

## 启动服务

### 方式一：一键启动（推荐）

在项目根目录执行，脚本按 MediaMTX → 算法 → 后端的顺序拉起，每个服务等到就绪接口通过才起下一个：

```powershell
.\start.all.ps1
```

常用参数：

```powershell
.\start.all.ps1 -OpenBrowser     # 起完自动打开 http://127.0.0.1:8080
.\start.all.ps1 -CheckOnly       # 只看当前哪些服务活着，不启动
.\start.all.ps1 -Stop            # 停掉算法与后端（按命令行精确匹配，不误杀其它 python）
```

### 方式二：两个窗口分别启动

`start.local.ps1` 会自动配好端口、模型路径、MediaMTX、key 和 conda 环境：

```powershell
# 窗口 1：算法服务 8000
.\start.local.ps1 -Algo

# 窗口 2：后端服务 8080
.\start.local.ps1 -Backend
```

被执行策略拦住时加前缀：

```powershell
powershell -ExecutionPolicy Bypass -File .\start.local.ps1 -Algo
```

不带参数运行会打印提示并退出（旧单体入口已删除）。

### 方式三：手动起（bash / 不用脚本）

```bash
# 算法服务（8000）
cd algo_service
ALGO_API_KEY=devkey \
ALGO_PORT=8000 \
RTSP_PUSH_BASE=rtsp://127.0.0.1:8554/live \
VP_WORKER_PROCS=1 \
python algo_main.py

# 后端服务（8080），另开一个终端
cd backend_service
BE_ALGO_API_KEY=devkey \
BE_ALGO_URL=http://127.0.0.1:8000 \
BE_PORT=8080 \
python backend_main.py
```

两个服务是两个独立进程，必须分别启动。

### 启动成功的判断

算法服务：

```powershell
curl -H "X-API-Key: devkey" http://127.0.0.1:8000/v1/health
```

后端服务日志必须出现这三行：

```text
[backend.db.database] 数据库初始化完成: sqlite:///.../vp_data.db
[backend] 'torch' in sys.modules = False     ← 必须是 False，后端不加载模型
[backend] 后端服务启动: 0.0.0.0:8080
```

接口验证：

```powershell
curl http://127.0.0.1:8080/api/events/summary
# {"event_count":1473,"session_count":30}
```

浏览器打开 `http://127.0.0.1:8080`，输入 RTSP 地址点「开始巡检」。

前端由后端进程一并托管（`frontend/` 作为 Flask 静态目录），没有第三个进程。

## 使用方式

1. 浏览器打开 `http://127.0.0.1:8080`。
2. 在页面输入 RTSP 地址后点击开始巡检。
3. 处理结果会写入：
   - `video_results/`：巡检录像
   - `snapshots/{session_id}/{事件目录}/`：事件截图（`1.jpg`~`4.jpg`）与分析结果
4. 页面入口：
   - `/snapshots`：快照浏览
   - `/qa`：历史数据问答

## SFTP 上传配置（可选）

`trans_video` 支持将生成视频通过 SFTP 上传到远程服务器。默认不上传：

```powershell
$env:VP_VIDEO_TRANSFER_ENABLE = "false"
```

需要上传时，先开启视频传输开关，再配置远程服务器信息：

```powershell
$env:VP_VIDEO_TRANSFER_ENABLE = "true"
```

为了安全，远程服务器信息必须通过环境变量配置，不要写死在代码里。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VP_SFTP_HOST` | 无 | SFTP 服务器地址 |
| `VP_SFTP_PORT` | `22` | SFTP 端口 |
| `VP_SFTP_USERNAME` | 无 | 用户名 |
| `VP_SFTP_PASSWORD` | 无 | 密码 |
| `VP_SFTP_REMOTE_DIR` | `/video/uav` | 远程保存目录 |

Windows PowerShell：

```powershell
$env:VP_SFTP_HOST = "example.com"
$env:VP_SFTP_PORT = "22"
$env:VP_SFTP_USERNAME = "root"
$env:VP_SFTP_PASSWORD = "your-password"
$env:VP_SFTP_REMOTE_DIR = "/video/uav"
```

Linux / macOS：

```bash
export VP_SFTP_HOST='example.com'
export VP_SFTP_PORT='22'
export VP_SFTP_USERNAME='root'
export VP_SFTP_PASSWORD='your-password'
export VP_SFTP_REMOTE_DIR='/video/uav'
```

## 常见问题

### 1. 后端启动就退出，日志 `BE_ALGO_API_KEY 未设置`

后端故意不提供无鉴权退路，key 为空会 `exit(2)`。设置 `BE_ALGO_API_KEY`，且必须与算法服务的 `ALGO_API_KEY` 相同。

### 2. 前端弹「算法服务鉴权失败」

两个 key 不一致。检查 `ALGO_API_KEY` 与 `BE_ALGO_API_KEY`。

### 3. 前端弹「算法服务不可用」/ 起流失败

- 8000 没起，或 `BE_ALGO_URL` 写错（结尾不要斜杠）
- 算法服务启动日志里的 `RTSP_PUSH_BASE 未设置` 需要补上
- 用 `curl -H "X-API-Key: devkey" http://127.0.0.1:8000/v1/health` 确认

### 4. 前端弹「显存不足」

算法服务返回 503 `NO_CAPACITY`，并发流超过显存容量。先停几路，或调小 `VP_MAX_STREAMS`，或把 `VP_WORKER_PROCS` 设为 `1` 只加载一份模型。

### 5. 端口被占用

三个服务各占各的端口，冲突时改对应变量：

| 冲突端口 | 改哪个变量 |
| --- | --- |
| 8000 | `ALGO_PORT`（同时改后端的 `BE_ALGO_URL`） |
| 8080 | `BE_PORT` |
| 8554 / 8888 | MediaMTX 自己的配置；`BE_MEDIAMTX_RTSP` 与 `BE_MEDIAMTX_HLS_PORT` 跟着改 |

### 6. 有画面但事件没有截图

看后端日志里的 `抓图器未就绪` / `没有取到任何截图`：

- `BE_GRAB_TIMEOUT_S` 太短（默认 10 秒），流还没出现就放弃了
- publish 地址拉不到：确认算法真的在推流（`-Algo` 分支里 `VP_STREAM_SINK=null` 会只编码不推流）
- 帧对齐失败会打 WARNING「帧对齐不可靠，截图可能偏移若干帧」，用 `tools/check_frame_alignment.py` 校验

### 7. 画面「未收到 HLS 播放地址」

MediaMTX 没起，或 `BE_MEDIAMTX_HLS_PORT` 与实际不符。本地可用 `VP_MEDIAMTX_AUTOSTART=1` 让服务自动拉起。

### 8. `No such file or directory: best_batch8.engine`

检测模型没有放到默认路径。解决：

- 把模型放到 `runs/detect/train61/weights/best_batch8.engine`
- 或设置 `VP_DETECT_MODEL` 指向实际路径

### 9. TensorRT engine 无法加载

`.engine` 文件通常和生成它的 GPU/CUDA/TensorRT 版本强绑定。换机器部署时，如果环境不一致，建议在目标机器重新导出 engine，或改用 `.pt/.onnx` 并设置 `VP_DETECT_MODEL`。

### 10. LLM 分析不生成

如果 `VP_LLM_ENABLE=false`，这是预期行为：跳过事件判定与分析，画面与录像仍正常。需要分析时设为 `true`，并检查：

- Ollama 是否正在运行
- `ollama list` 是否能看到 `VP_OLLAMA_MODEL`
- `snapshots/` 下是否生成了事件图片
- `prompt_template/` 下是否有对应类别的 prompt 文件（模板由**后端**读取，位置在项目根）

### 11. Ollama 明明有独立显卡却没走 GPU（分析慢到不可用）

**症状**：`ollama ps` 里 `PROCESSOR` 一列显示 `100% CPU` 或大部分是 CPU；`ollama run` 生成速度只有几到十几 tok/s；`ollama serve` 启动日志里能看到：

```text
failure during llama-server GPU discovery ... exit status 0xc0000005
inference compute ... library=cpu
total_vram="0 B"
```

**这里踩过的坑**：这不是版本问题也不是 PATH 冲突。在开发机（RTX 5070 Ti / 驱动 591.86 / Windows）上，Ollama **预览版 0.30.12-rc0 和稳定版 0.31.1 都会崩**；把系统里的 CUDA Toolkit 从 PATH 移除**也无效**。

**根因**：Ollama 从分离的子目录（`lib/ollama/cuda_v12` 等）加载 `ggml-cuda.dll` 时，依赖 DLL 解析异常直接段错误、回退 CPU。CUDA 后端本身没坏——把 dll 和 `llama-server.exe` 放同一目录就能正常识别 GPU。

**修复：把 `cuda_v12` 的 DLL 平铺到 `lib/ollama` 主目录，并把后端子目录移走**

假设 Ollama 装在 `D:\Ollama`：

```powershell
# 停 Ollama
taskkill /F /IM "ollama.exe" 2>$null
taskkill /F /IM "ollama app.exe" 2>$null

# 平铺 cuda_v12 的 dll 到 llama-server.exe 所在目录
Copy-Item "D:\Ollama\lib\ollama\cuda_v12\*.dll" "D:\Ollama\lib\ollama\"

# 把后端子目录移出 lib，避免被再次扫描到而崩溃
New-Item -ItemType Directory -Force "D:\Ollama\_backends_disabled" | Out-Null
Move-Item "D:\Ollama\lib\ollama\cuda_v12" "D:\Ollama\_backends_disabled\"
Move-Item "D:\Ollama\lib\ollama\cuda_v13" "D:\Ollama\_backends_disabled\" -ErrorAction SilentlyContinue
Move-Item "D:\Ollama\lib\ollama\vulkan"   "D:\Ollama\_backends_disabled\" -ErrorAction SilentlyContinue

# 重启并验证
Start-Process "D:\Ollama\ollama.exe" -ArgumentList "serve"
Start-Sleep 5
& "D:\Ollama\ollama.exe" ps   # PROCESSOR 应显示 "100% GPU"
```

正常时 `nvidia-smi` 能看到显存占用（qwen3.5:9b 约 15.6 GiB），`eval rate` 应有 100+ tok/s。

**⚠️ 升级或重装 Ollama 会覆盖 `lib/ollama`、恢复子目录结构，需要再执行一次上面的平铺步骤。**

### 12. 输出视频为空 / 无法播放（OpenH264 加载失败）

**症状**：程序看似正常结束、日志打出 `视频写入完成`，但 `video_results/` 里的 mp4 是 0 KB 或损坏；启动日志里能看到：

```text
Failed to load OpenH264 library: openh264-1.8.0-win64.dll
    Please check environment and/or download library: https://github.com/cisco/openh264/releases

[libopenh264 @ ...] Incorrect library version loaded
[ERROR:0@0.020] global cap_ffmpeg_impl.hpp:3264 open Could not open codec libopenh264, error: Unspecified error (-22)
[ERROR:0@0.020] global cap_ffmpeg_impl.hpp:3281 open VIDEOIO/FFMPEG: Failed to initialize VideoWriter
```

**根因**：`algo_service/vp/streaming/vision_model.py` 用 `cv2.VideoWriter_fourcc(*'avc1')`（H.264）编码 mp4。OpenCV Python 在 Windows 下的 H.264 编码依赖 Cisco 的 `openh264-<version>-win64.dll`，pip 安装 `opencv-python` 时**不会**自带这个 dll——因专利授权原因，Cisco 要求运行时自行下载。opencv-python 4.11.0 锁定的文件名是 `openh264-1.8.0-win64.dll`。

注意：`VideoWriter.isOpened()` 在缺 dll 时仍会返回 `True`，之后每一帧 `write()` 静默丢弃，看不到运行时报错，只能靠启动日志和最终文件大小发现。

**修复：下载 Cisco 官方 dll，放到 python.exe 同级目录**

1. 从 Cisco 官方 CDN 下载（GitHub releases 也是重定向到这里，国内网络更稳）：

   ```
   http://ciscobinary.openh264.org/openh264-1.8.0-win64.dll.bz2
   ```

2. 解压得到 `openh264-1.8.0-win64.dll`（约 825 KB）。

3. 放到 **python.exe 同级目录**（Windows LoadLibrary 最优先扫描的位置）。假设 conda 环境是 `minimind`、位于 `D:\anaconda3\envs\minimind\`：

   ```powershell
   Copy-Item .\openh264-1.8.0-win64.dll D:\anaconda3\envs\minimind\
   ```

   ⚠️ 放到 `site-packages\cv2\` 目录**无效**（Python 3.8+ DLL 加载策略收紧，那个目录不在搜索路径上）。也可以放到 `C:\Windows\System32\`，但会污染系统，不推荐。

4. 验证：

   ```powershell
   python -c "import cv2, numpy as np; w = cv2.VideoWriter('probe.mp4', cv2.VideoWriter_fourcc(*'avc1'), 30, (320,240)); w.write(np.zeros((240,320,3),dtype=np.uint8)); w.release()"
   ```

   看到 `OpenH264 Video Codec provided by Cisco Systems, Inc.`（且不再出现 `Failed to load`）就算修好。

**如果不想折腾 dll**：把 [algo_service/vp/streaming/vision_model.py](algo_service/vp/streaming/vision_model.py) 里的 `fourcc = cv2.VideoWriter_fourcc(*'avc1')` 改成 `*'mp4v'` 也能立刻跑通，代价是文件体积略大、部分播放器兼容性稍差。

**opencv-python 版本对应的 openh264 版本**：需要哪个版本以启动日志中报错的文件名为准（如 `openh264-2.3.1-win64.dll` 就下 2.3.1）。

### 13. 跑单元测试报 `No module named tests.test_backend`

直接按文件运行，不要用 `-m unittest`（会被 site-packages 里的同名 `tests` 包挡住）：

```powershell
python tests/test_backend.py
```

## 目录结构

项目根只有两个**自包含的服务目录**，各自的代码、资产、配置、日志、测试都在自己的根下。
把其中一个目录整体拷到另一台机器，装好它自己的 `requirements.txt` 就能跑。

```text
drone_system/
├── algo_service/                 # 算法服务根（可整体拷走）
│   ├── algo_main.py                入口
│   ├── vp/                         全部算法代码
│   ├── model_bin/                  检测/分割模型（不进 Git）
│   ├── bytetrack.yaml              跟踪参数
│   ├── fonts/                      画框字体
│   ├── logs/                       algo-api.log / worker*.log
│   ├── tests/                      test_frame_message.py
│   ├── tools/                      联调脚本
│   └── requirements.txt            算法依赖
├── backend_service/              # 后端服务根（可整体拷走）
│   ├── backend_main.py             入口
│   ├── backend/                    全部后端代码
│   ├── frontend/                   页面（Flask 静态目录）
│   ├── prompt_template/            提示词模板（只有后端读）
│   ├── snapshots/                  事件截图（不进 Git）
│   ├── video_results/              巡检录像（不进 Git）
│   ├── logs/                       backend.log
│   ├── vp_data.db                  SQLite 数据库（不进 Git）
│   ├── tests/                      test_backend.py
│   ├── tools/                      存量修复脚本
│   └── requirements.txt            后端依赖
├── docs/                         设计文档
├── temp/                         临时验证脚本（不进 Git）
├── start.all.ps1                 一键起两个服务
├── start.local.ps1               单服务启动，环境变量的唯一来源
└── README.md
```

两个服务互不 import，可以用两条命令自检（都应为空）：

```bash
grep -rnE "^\s*(from vp|import vp)" backend_service/backend backend_service/backend_main.py
grep -rnE "^\s*(from backend|import backend)" algo_service/vp algo_service/algo_main.py
```

### 入口

| 入口 | 作用 |
| --- | --- |
| `algo_service/algo_main.py` | 算法服务启动（FastAPI + uvicorn，单 API 进程） |
| `backend_service/backend_main.py` | 后端服务启动（Flask + Socket.IO） |
| `start.all.ps1` | 一键启动/停止/检查 |
| `start.local.ps1` | 单服务启动，所有环境变量的唯一来源 |

### 算法侧 `algo_service/vp/`

| 路径 | 作用 |
| --- | --- |
| `algo_service/vp/api/` | FastAPI 应用、起停流接口、帧 WebSocket、job 注册表 |
| `algo_service/vp/streaming/` | 推理流水线、帧消息构造、推流编码 |
| `algo_service/vp/processors/` | 检测、分割、OCR |
| `algo_service/vp/tracker/` | ByteTrack |
| `algo_service/vp/io/` | 视频读写、异步编码、画框 |
| `algo_service/vp/locate/` | 像素坐标 → 经纬度 |
| `algo_service/vp/streaming/frame_message.py` | 每帧 `items_info` 的组装（后端唯一的数据来源） |

### 后端侧 `backend_service/backend/`

| 路径 | 作用 |
| --- | --- |
| `backend_service/backend/api/routes.py` | 全部 REST 接口 + Socket.IO 事件 |
| `backend_service/backend/streaming/manager.py` | 起流/停流/终态/断连全流程 |
| `backend_service/backend/streaming/job.py` | 单路流状态机 + 帧管道 |
| `backend_service/backend/algo/client.py` | 算法服务客户端（HTTP 控制面 + WS 数据面） |
| `backend_service/backend/capture/grabber.py` | ffmpeg 拉流 → 环形缓冲，供截图取帧 |
| `backend_service/backend/capture/recorder.py` | 录像与结果目录清理 |
| `backend_service/backend/events/judge.py` / `store.py` | 事件判定 / 截图落盘入库 |
| `backend_service/backend/analysis/worker.py` | 停流后调 `/v1/analyze` 并回填 |
| `backend_service/backend/analysis/prompt.py` | 读 `prompt_template/`、注入上下文、拼完整提示词 |
| `backend_service/backend/db/` | 数据库（表结构、查询、巡检区间） |
| `backend_service/backend/llm/qa.py` | 历史数据问答 |
| `backend_service/backend/core/` | 后端自带的通用工具（logging / markdown / mediamtx / trans_video） |

后端内部依赖方向单向：`api → streaming → {algo, capture, events, analysis} → db · llm → core`。反方向不允许；接口层不写业务规则，业务层不 import flask。

后端启动时会打印 `'vp' in sys.modules = False` 与 `'torch' in sys.modules = False`，两者都必须为 False。

后端启动时还会打印 `'vp' in sys.modules = False`——跑起来的后端进程里确实一个 vp 模块都没加载。

`backend/core/` 里是四个通用工具，原来是 `vp` 的共享代码，现在归后端维护：日志配置、Markdown 渲染与 VLM 输出解析、本机 MediaMTX 自启动、录像 SFTP 上传。

其中 **`markdown.py`、`mediamtx.py`、`trans_video.py` 都是全仓库唯一实现**，算法侧对应的三份文件都已删除：

- `/v1/analyze` 只返回 `raw_markdown`，判定、置信度、严重等级的解析与入库由 `markdown.py` 做；
- `vp/runtime/mediamtx.py` 本来就是没人调用的死代码；
- 录像的存储与上传归后端，算法只产出 mp4，不再读 `VP_VIDEO_TRANSFER_ENABLE`。

`logging.py` 是后端专属的日志实现（写 `logs/backend.log`），算法用自己的 `vp/logging_config.py`（写 `logs/algo-*.log`）。两份各管各的进程，没有共用关系。

## 部署检查清单

- [ ] conda 环境已创建并安装 `requirements-algo.txt`
- [ ] `ALGO_API_KEY` 与 `BE_ALGO_API_KEY` 已设置且一致
- [ ] `RTSP_PUSH_BASE` 指向真实可用的 MediaMTX
- [ ] 检测模型路径存在，`VP_DETECT_MODEL` 配置正确
- [ ] 如需分割，`VP_SEG_MODEL` 配置正确
- [ ] FFmpeg 在 PATH 中，或 `BE_FFMPEG_BIN` 已指定
- [ ] MediaMTX 已在 8554/8888 监听
- [ ] Ollama 已启动，模型已拉取
- [ ] `video_results/`、`snapshots/`、`img_for_analyze/` 目录存在
- [ ] 服务端机器能访问无人机 RTSP
- [ ] 端口 8000 / 8080 / 8554 / 8888 未被占用
- [ ] 后端启动日志中 `'torch' in sys.modules = False`
