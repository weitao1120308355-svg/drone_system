# Two Circle Vibecoding Spilt

无人机/视频流视觉处理服务：基于 Flask + Socket.IO 提供 Web 页面，接收 RTSP/本地视频流，执行 YOLO 检测/跟踪、事件快照保存，并在巡检结束后调用本地 Ollama 多模态模型生成事件分析与总结。

## 功能概览

- Web 页面实时预览处理后的视频帧
- Socket.IO 控制开始/停止视频流处理
- YOLO 目标检测 + ByteTrack 跟踪
- 可选 YOLO 分割与 OCR 处理
- 事件快照保存到 `snapshots/`
- 基于 `prompt_template/` 的本地 LLM/VLM 事件分析
- 处理后视频保存到 `video_results/`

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

建议部署环境：

- Python 3.10 或 3.11
- NVIDIA GPU + CUDA 环境（强烈建议；TensorRT `.engine` 模型通常依赖生成它时匹配的 CUDA/TensorRT 环境）
- OpenCV 可读取输入视频/RTSP
- Ollama，用于事件图片分析
- 本地已拉取 Ollama 模型，默认：`qwen3.5:9b`

Python 主要依赖根据代码 import 推断如下：

```bash
pip install flask flask-socketio opencv-python numpy torch ultralytics scipy pillow langchain langchain-ollama paramiko
```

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

## 创建虚拟环境

### Windows / PowerShell

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install flask flask-socketio opencv-python numpy torch ultralytics scipy pillow langchain langchain-ollama paramiko
```

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
pip install flask flask-socketio opencv-python numpy torch ultralytics scipy pillow langchain langchain-ollama paramiko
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

### 必填/常用变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `VP_HOST` | `0.0.0.0` | Web 服务监听地址 |
| `VP_PORT` | `80` | Web 服务端口。非管理员建议改成 `5000` 或 `8000` |
| `VP_DETECT_MODEL` | `runs\detect\train61\weights\best_batch8.engine` | YOLO 检测模型路径 |
| `VP_SEG_MODEL` | `model_bin/best-seg.engine` | YOLO 分割模型路径 |
| `VP_OLLAMA_MODEL` | `qwen3.5:9b` | Ollama 模型名 |
| `VP_DEFAULT_VIDEO` | 空 | 前端不传 `rtsp_url` 时使用的默认视频/RTSP 地址 |
| `VP_VIDEO_RESULTS_DIR` | `video_results` | 处理后视频保存目录 |

### Windows / PowerShell 示例

```powershell
$env:VP_PORT = "5000"
$env:VP_DETECT_MODEL = "runs\detect\train61\weights\best_batch8.engine"
$env:VP_OLLAMA_MODEL = "qwen3.5:9b"
$env:VP_DEFAULT_VIDEO = "D:\video_bin\resize\6.mp4"
```

### Linux / macOS 示例

```bash
export VP_PORT=5000
export VP_DETECT_MODEL='runs/detect/train61/weights/best_batch8.engine'
export VP_OLLAMA_MODEL='qwen3.5:9b'
export VP_DEFAULT_VIDEO='/data/video_bin/resize/6.mp4'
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

```bash
python vp_main.py
```

默认监听：

```text
http://127.0.0.1:80
```

如果 `80` 端口权限不足，设置 `VP_PORT=5000` 后访问：

```text
http://127.0.0.1:5000
```

## 使用方式

1. 浏览器打开服务地址。
2. 在页面输入 RTSP 地址或本地视频路径。
3. 点击开始处理。
4. 处理结果会写入：
   - `video_results/`：处理后视频
   - `snapshots/`：事件快照与分析结果
   - `img_for_analyze/`：待分析图片
5. 快照页面：
   - `/snapshots`

如果页面没有填写地址，后端会使用 `VP_DEFAULT_VIDEO`。

## SFTP 上传配置（可选）

`vp/streaming/trans_video.py` 支持将生成视频通过 SFTP 上传到远程服务器。为了安全，远程服务器信息必须通过环境变量配置，不要写死在代码里。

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

当前 `handle_stop_stream()` 里上传调用是注释状态：

```python
# trans_video(video_id)
```

需要上传时再取消注释，并确保上面的环境变量已配置。

## 常见问题

### 1. `No such file or directory: best_batch8.engine`

检测模型没有放到默认路径。解决：

- 把模型放到 `runs/detect/train61/weights/best_batch8.engine`
- 或设置 `VP_DETECT_MODEL` 指向实际路径

### 2. TensorRT engine 无法加载

`.engine` 文件通常和生成它的 GPU/CUDA/TensorRT 版本强绑定。换机器部署时，如果环境不一致，建议在目标机器重新导出 engine，或改用 `.pt/.onnx` 并设置 `VP_DETECT_MODEL`。

### 3. 80 端口启动失败

普通用户可能没有权限监听 80 端口。改用：

```bash
export VP_PORT=5000
python vp_main.py
```

Windows PowerShell：

```powershell
$env:VP_PORT = "5000"
python vp_main.py
```

### 4. 前端点击开始后没有画面

检查：

- `rtsp_url` 是否可被服务器机器访问
- 本地视频路径是否是服务器机器上的路径，不是浏览器电脑上的路径
- OpenCV 是否能读取该视频/RTSP
- `video_results/` 目录是否存在且可写
- 后端控制台和 `vp/*/*.log` 日志

### 5. LLM 分析不生成

检查：

- Ollama 是否正在运行
- `ollama list` 是否能看到 `VP_OLLAMA_MODEL`
- `snapshots/` 下是否生成了事件图片
- `prompt_template/` 下是否有对应类别的 prompt 文件

## 开发提示

- 主入口：`vp_main.py`
- Web 应用工厂：`vp/web/app_factory.py`
- 路由和 Socket.IO 事件：`vp/web/routes.py`
- 流处理调度：`vp/streaming/service.py`
- 视觉主管道：`vp/streaming/vision_model.py`
- 检测模型：`vp/processors/detector.py`
- 分割模型：`vp/processors/segmentor.py`
- LLM 分析：`vp/llm/analyzer.py`

## 部署检查清单

- [ ] Python 虚拟环境已创建并安装依赖
- [ ] 检测模型路径存在，`VP_DETECT_MODEL` 配置正确
- [ ] 如需分割，`VP_SEG_MODEL` 配置正确
- [ ] Ollama 已启动，模型已拉取
- [ ] `video_results/`、`snapshots/`、`img_for_analyze/` 目录存在
- [ ] 服务端机器能访问 RTSP/视频路径
- [ ] 端口未被占用，必要时设置 `VP_PORT=5000`
