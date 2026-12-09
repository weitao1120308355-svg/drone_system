"""
算法服务配置。

只读算法服务自己的环境变量（ALGO_* / RTSP_PUSH_BASE / FFMPEG_* / STREAM_FPS / WS_* / LLM_*）。
旧单体遗留的 VP_HOST、VP_PORT、VP_DB_PATH、VP_VIDEO_RESULTS_DIR、VP_SFTP_*、VP_MEDIAMTX_* 一律忽略。
"""

import os

from pydantic_settings import BaseSettings, SettingsConfigDict

API_VERSION = "v1"
FRAME_SCHEMA = "v1"
SERVICE_VERSION = os.getenv("ALGO_VERSION", "1.0.0")


def _env_int(name, default):
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return int(default)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    # 监听
    host: str = "0.0.0.0"
    port: int = 8000
    api_key: str = ""                     # ALGO_API_KEY，必填；空 = 拒绝所有请求

    # 推流
    rtsp_push_base: str = ""              # RTSP_PUSH_BASE，必填；例如 rtsp://ip:8554/live
    ffmpeg_bin: str = ""                  # FFMPEG_BIN，空时回退到代码里的内置路径
    video_encoder: str = "h264_nvenc"
    stream_fps: int = 30

    # 行为
    ffmpeg_max_restarts: int = 3
    job_retention_s: int = 600
    ws_buffer_frames: int = 512
    ws_max_connections_per_job: int = 4
    llm_timeout_s: int = 60
    callback_timeout_s: int = 5

    # LLM
    llm_enable: bool = False              # VP_LLM_ENABLE 由流水线读；这里用独立开关便于接口侧判断

    # 进程池（沿用现有变量名）
    worker_procs: int = 4
    streams_per_proc: int = 2
    max_streams: int = 8

    @classmethod
    def from_env(cls) -> "Settings":
        """从环境变量构造。字段名与变量名的映射在这里集中写，避免大小写/下划线歧义。"""
        s = cls()
        s.host = os.getenv("ALGO_HOST", "0.0.0.0")
        s.port = _env_int("ALGO_PORT", 8000)
        s.api_key = (os.getenv("ALGO_API_KEY") or "").strip()
        s.rtsp_push_base = (os.getenv("RTSP_PUSH_BASE") or "").strip().rstrip("/")
        s.ffmpeg_bin = (os.getenv("FFMPEG_BIN") or "").strip()
        s.video_encoder = (os.getenv("VIDEO_ENCODER") or "h264_nvenc").strip() or "h264_nvenc"
        s.stream_fps = _env_int("STREAM_FPS", 30)
        s.ffmpeg_max_restarts = _env_int("FFMPEG_MAX_RESTARTS", 3)
        s.job_retention_s = _env_int("JOB_RETENTION_S", 600)
        s.ws_buffer_frames = _env_int("WS_BUFFER_FRAMES", 512)
        s.ws_max_connections_per_job = _env_int("WS_MAX_CONNECTIONS_PER_JOB", 4)
        s.llm_timeout_s = _env_int("LLM_TIMEOUT_S", 60)
        s.callback_timeout_s = _env_int("CALLBACK_TIMEOUT_S", 5)
        s.llm_enable = (os.getenv("VP_LLM_ENABLE", "false").strip().lower()
                        not in {"0", "false", "no", "off", "disable", "disabled"})
        s.worker_procs = _env_int("VP_WORKER_PROCS", 4)
        s.streams_per_proc = _env_int("VP_STREAMS_PER_PROC", 2)
        s.max_streams = _env_int("VP_MAX_STREAMS", 8)
        return s

    def validate_for_startup(self):
        """返回需要打印的严重配置问题（不阻止启动：缺 key 时按文档拒绝所有请求）。"""
        problems = []
        if not self.api_key:
            problems.append("ALGO_API_KEY 未设置：所有请求都会返回 401（不会退化为无鉴权）")
        if not self.rtsp_push_base:
            problems.append("RTSP_PUSH_BASE 未设置：无法推流，所有启动请求都会失败")
        return problems

    def publish_url(self, stream_key: str) -> str:
        return f"{self.rtsp_push_base}/{stream_key}" if self.rtsp_push_base else ""
