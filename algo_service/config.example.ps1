# =========================================================
# 算法服务配置模板
#   复制为 config.local.ps1 后按现场修改；config.local.ps1 不进 Git。
#   只有算法服务读的变量放本文件；与后端共享的见末尾「跨服务契约」。
# =========================================================

# ------------------------- 服务 -------------------------
$env:ALGO_HOST = "0.0.0.0"
$env:ALGO_PORT = "8000"
$env:ALGO_API_KEY = "devkey"                  # 后端 BE_ALGO_API_KEY 必须与此相同
$env:ALGO_LOG_LEVEL = "INFO"

# ------------------------- 模型 -------------------------
$env:VP_DETECT_MODEL = "model_bin\yolo12l_20261014.pt"
$env:VP_SEG_MODEL = "model_bin\best-seg.engine"
$env:DETECT_CONF = "0.20"                     # 默认类别阈值
$env:DETECT_BASE_CONF = "0.20"

# ------------------------- 绘制 -------------------------
# "fast" = cv2 画框 + 行级文字 sprite 缓存（默认）；"pil" = 原 PIL 整帧路径，可一键回退
$env:VP_RENDER_BACKEND = "fast"
$env:VP_MAX_DRAW_TARGETS = "10"
$env:VP_MAX_LABEL_TARGETS = "6"

# ------------------------- 解码 -------------------------
# "cv2"  = cv2.VideoCapture + FFmpeg（默认）
# "pyav" = PyAV，可感知损坏帧、多线程解码（需要 pip install av，没装会自动降级 cv2）
$env:VP_RTSP_BACKEND = "cv2"

# ------------------------- 编码推流 -------------------------
$env:VIDEO_ENCODER = "h264_nvenc"
$env:STREAM_FPS = "30"
# 只编码不推流（验证纯算法性能时打开）
# $env:VP_STREAM_SINK = "null"

# ------------------------- worker -------------------------
$env:VP_WORKER_PROCS = "1"                    # 1 = 进程内联；>1 起进程池
$env:VP_MAX_STREAMS = "4"
# 4 个 worker 同时冷启动时加载 torch+OCR 可能超过默认 12s，本机调大避免重启风暴
$env:VP_WORKER_HB_TIMEOUT = "40"

# ------------------------- 本地联调 -------------------------
# 本地模拟遥测（真机数据优先）；不需要时留空
$env:VP_MOCK_TELEMETRY = "vp/locate/mock_example.json"

# ------------------------- Python 解释器 -------------------------
# 优先绝对路径，找不到才退回 conda run（conda 没 init 时 activate 会报错）
$AlgoPython = "D:\anaconda3\envs\minimind\python.exe"
$AlgoCondaEnv = "minimind"


# =========================================================
# 跨服务契约
#   下面几项后端也读，两边必须一致，否则事件链路断裂或拉不到流。
#   改这里的任何一个值，都要同步改 backend_service\config.local.ps1。
# =========================================================

# 流媒体地址：算法推到这里，后端从这里拉流/探测
$env:MEDIAMTX_RTSP = "rtsp://127.0.0.1:8554/live"

# 是否让 VLM 判事件：false = 只检测不判事件（后端也不再调 Ollama）
$env:VP_LLM_ENABLE = "false"
$env:VP_OLLAMA_MODEL = "qwen3.5:9b"

# 前端没传 rtsp_url 时的兜底视频；留空表示不兜底
$env:VP_DEFAULT_VIDEO = ""

# 日志级别：DEBUG / INFO / WARNING
$env:VP_LOG_LEVEL = "INFO"
