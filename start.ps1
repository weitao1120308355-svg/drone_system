# Windows PowerShell startup script
# Usage: run in project root:
#   .\start.ps1
# If execution policy blocks it, run:
#   powershell -ExecutionPolicy Bypass -File .\start.ps1

$ErrorActionPreference = "Stop"

# Change to this script directory so relative paths work.
Set-Location $PSScriptRoot

# =========================
# Basic service config
# =========================
$env:VP_HOST = "0.0.0.0"
$env:VP_PORT = "80"

# Default video/RTSP when frontend does not send rtsp_url.
# Leave empty if you do not need a default video.
# Example: "D:\path\to\your\video.mp4" or "rtsp://user:pass@host/stream"
$env:VP_DEFAULT_VIDEO = ""

# Output directory for processed videos.
$env:VP_VIDEO_RESULTS_DIR = "video_results"

# SQLite database file location (default: project root \ vp_data.db).
$env:VP_DB_PATH = "vp_data.db"

# =========================
# Model config
# =========================
$env:VP_DETECT_MODEL = "model_bin\yolo12l_0907.pt"
$env:VP_SEG_MODEL = "model_bin\best-seg.engine"

# =========================
# RTSP decode backend
# =========================
# "cv2"  = 走 cv2.VideoCapture + FFmpeg (默认, 兼容原有行为)
# "pyav" = 走 PyAV, 可感知损坏帧、多线程解码 (需要 `pip install av`)
$env:VP_RTSP_BACKEND = "pyav"

# =========================
# LLM / Ollama config
# =========================
# Default: disabled. Set to "true" only when Ollama and LangChain dependencies are ready.
$env:VP_LLM_ENABLE = "false"
$env:VP_OLLAMA_MODEL = "qwen3.5:9b"

# =========================
# Video transfer / SFTP config
# =========================
# Default: disabled. Set to "true" only when SFTP host/user/password are configured.
# For local development, copy this file to start.local.ps1 and fill in real credentials there.
# start.local.ps1 is ignored by git.
$env:VP_VIDEO_TRANSFER_ENABLE = "false"
$env:VP_SFTP_HOST = ""        # e.g. 192.168.1.x
$env:VP_SFTP_PORT = "22"
$env:VP_SFTP_USERNAME = ""    # SFTP username
$env:VP_SFTP_PASSWORD = ""    # SFTP password
$env:VP_SFTP_REMOTE_DIR = ""  # e.g. /home/uav/video

# =========================
# Conda / Python config
# =========================
$CondaEnv = "yolox"

Write-Host "Starting visual processing service..." -ForegroundColor Green
Write-Host "Current Conda env: $($env:CONDA_DEFAULT_ENV)"
Write-Host "Target Conda env: $CondaEnv"
Write-Host "URL: http://127.0.0.1:$($env:VP_PORT)"
Write-Host "LLM enabled: $($env:VP_LLM_ENABLE)"
Write-Host "Video transfer enabled: $($env:VP_VIDEO_TRANSFER_ENABLE)"
Write-Host "Detect model: $($env:VP_DETECT_MODEL)"
Write-Host "Segment model: $($env:VP_SEG_MODEL)"

# 旧单体 vp_main.py 已删除（2026-12-09），业务全部迁到 backend。
# 请改用带服务参数的新脚本：
#   .\start.local.ps1 -Algo      算法服务 8000
#   .\start.local.ps1 -Backend   后端服务 8080（含前端）
#   .\start.all.ps1              两个一起起
Write-Host "旧单体 vp_main.py 已删除，请用 start.local.ps1 -Algo / -Backend，或 start.all.ps1" -ForegroundColor Yellow
exit 1
