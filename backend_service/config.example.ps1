# =========================================================
# 后端服务配置模板
#   复制为 config.local.ps1 后按现场修改；config.local.ps1 不进 Git。
#   只有后端服务读的变量放本文件；与算法共享的见末尾「跨服务契约」。
# =========================================================

# ------------------------- 服务 -------------------------
$env:BE_HOST = "0.0.0.0"
$env:BE_PORT = "8080"
$env:BE_ALGO_URL = "http://127.0.0.1:8000"     # 结尾不要斜杠
$env:BE_ALGO_API_KEY = "devkey"                # 必须与算法 ALGO_API_KEY 相同

# ------------------------- 流媒体 -------------------------
$env:BE_MEDIAMTX_HLS_PORT = "8888"
$env:BE_HLS_PUBLIC_HOST = ""                   # 浏览器看到的主机名与后端不同时才填

# 本机 MediaMTX 自启（仅本地联调用）
#   1 = 启动时自动拉起本机 MediaMTX；线上服务器保持 0，否则会和线上流媒体抢 8554。
#   端口已被占用（例如手动开着 mediamtx）时会自动跳过，不会重复启动。
$env:VP_MEDIAMTX_AUTOSTART = "1"
$env:VP_MEDIAMTX_BIN = "D:\edge下载\mediamtx_v1.17.0\mediamtx.exe"
$env:VP_MEDIAMTX_START_TIMEOUT = "15"

# ------------------------- 存储 -------------------------
$env:BE_DB_PATH = "vp_data.db"                 # 相对服务根 backend_service\
$env:BE_SNAPSHOT_DIR = "snapshots"             # 不能随便改：数据库回填按这个前缀匹配
$env:BE_VIDEO_DIR = "video_results"            # 录像目录，录像只由后端产出
$env:BE_FFMPEG_BIN = ""                        # 空则从 PATH 取 ffmpeg

# ------------------------- 抓图 / 分析 -------------------------
$env:BE_GRAB_TIMEOUT_S = "10"
$env:BE_GRAB_BUFFER_FRAMES = "60"              # 环形缓冲帧数，30fps 约 2 秒
$env:BE_ANALYZE_TIMEOUT_S = "120"

# ------------------------- 录像上传（SFTP） -------------------------
# 注意：变量名是 BE_SFTP_*，旧的 VP_SFTP_* 仍兼容（代码优先读 BE_，读不到回落 VP_）。
$env:BE_VIDEO_TRANSFER_ENABLE = "false"        # true 时停流后把录像传到远端
$env:BE_SFTP_HOST = ""
$env:BE_SFTP_PORT = "22"
$env:BE_SFTP_USERNAME = ""
$env:BE_SFTP_PASSWORD = ""                     # 明文存在本文件；config.local.ps1 不进 Git
$env:BE_SFTP_REMOTE_DIR = "/home/uav/video"

# ------------------------- GPS 位置模拟（可选） -------------------------
# 没真机时让后端自己生成遥测，走与前端完全相同的链路（前端照样收到 drone_position，
# 算法照样从 /v1/streams/{job_id}/telemetry 拿到坐标）。
# 值 = JSON 文件路径（相对后端服务根）或内联 JSON 字符串；留空 = 不模拟。
# 参数：dock_lat / dock_lon / dock_alt / flight_alt / speed_mps / heading_deg /
#       pitch_deg / total_zoom / height_bias
$env:BE_MOCK_TELEMETRY = "mock_example.json"

# ------------------------- Python 解释器 -------------------------
$BackendPython = "D:\anaconda3\envs\minimind\python.exe"
$BackendCondaEnv = "minimind"


# =========================================================
# 跨服务契约
#   下面几项算法也读，两边必须一致，否则事件链路断裂或拉不到流。
#   改这里的任何一个值，都要同步改 algo_service\config.local.ps1。
# =========================================================

# 流媒体地址：算法推到这里，后端从这里拉流/探测
$env:MEDIAMTX_RTSP = "rtsp://127.0.0.1:8554/live"

# 是否让 VLM 判事件：false = 不判事件（不调 Ollama，不产事件）
$env:VP_LLM_ENABLE = "false"
$env:VP_OLLAMA_MODEL = "qwen3.5:9b"

# 前端没传 rtsp_url 时的兜底视频；留空表示不兜底
$env:VP_DEFAULT_VIDEO = ""

# 日志级别：DEBUG / INFO / WARNING
$env:VP_LOG_LEVEL = "INFO"
