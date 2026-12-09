"""后端服务配置。

只读后端自己的 BE_* 变量，以及文档 4.2 里约定沿用的 VP_* 变量。
不在这里 import 任何 vp 模块：backend.db 在 import 时就会按 VP_DB_PATH 建引擎，
必须先由 backend_main.py 把环境变量设好。
"""

import os

DEFAULT_TASK_NAME = '交安设施巡查变焦-8倍'
DEFAULT_DEVICE_ID = '001'
DEFAULT_HEIGHT_BIAS = 12
DEFAULT_ZOOM_FACTOR = 8


def _env_str(name, default=''):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip()


def _env_int(name, default):
    raw = _env_str(name)
    if not raw:
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return int(default)


def _env_float(name, default):
    raw = _env_str(name)
    if not raw:
        return float(default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(default)


def _env_bool(name, default=False):
    raw = os.getenv(name)
    if raw is None:
        return bool(default)
    return raw.strip().lower() not in {'0', 'false', 'no', 'off', 'disable', 'disabled'}


class Settings:
    """后端进程的全部可配置项（文档 4.2）。"""

    # ---- 监听 ----
    host = '0.0.0.0'
    port = 8080

    # ---- 算法服务 ----
    algo_url = 'http://127.0.0.1:8000'
    algo_api_key = ''

    # ---- 流媒体 ----
    mediamtx_rtsp = 'rtsp://127.0.0.1:8554/live'
    mediamtx_hls_port = 8888
    hls_public_host = ''

    # ---- 存储 ----
    db_path = 'vp_data.db'
    snapshot_dir = 'snapshots'
    video_dir = 'video_results'

    # ---- 抓图 / 分析 / 录像 ----
    grab_buffer_frames = 60
    grab_timeout_s = 10.0
    analyze_timeout_s = 120.0
    video_transfer_enable = False
    ffmpeg_bin = ''

    # ---- 业务开关（沿用旧单体） ----
    llm_enable = True          # VP_LLM_ENABLE：false 时不判事件（文档 8.4 前提）
    default_video = ''         # VP_DEFAULT_VIDEO
    ollama_model = 'qwen3.5:9b'

    # ---- 进程内固定值（不开放配置，文档未给变量名） ----
    stream_fps = 30            # 仅用于帧对齐换算；以算法服务 /v1/streams 返回的 fps 为准
    http_timeout_s = 5.0       # 起流/停流/查询的超时（文档 7.1 第 5 步）
    ws_reconnect_max = 5       # WS 断线重连次数（文档 7.2）
    hls_wait_s = 5.0           # 等 HLS 可读的最长时间（文档 7.1 第 6 步）
    stop_wait_s = 10.0         # 起流前清理旧流，等终态的最长时间（文档 7.1 第 1 步）

    def __init__(self):
        # 项目根目录：backend/ 的上一级。所有相对路径都以它为准。
        self.root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self._load_from_env()

    # ------------------------------------------------------------------ 读环境
    def _load_from_env(self):
        self.host = _env_str('BE_HOST', self.host) or self.host
        self.port = _env_int('BE_PORT', self.port)

        self.algo_url = (_env_str('BE_ALGO_URL', self.algo_url) or self.algo_url).rstrip('/')
        self.algo_api_key = _env_str('BE_ALGO_API_KEY')

        self.mediamtx_rtsp = (_env_str('BE_MEDIAMTX_RTSP', self.mediamtx_rtsp)
                              or self.mediamtx_rtsp).rstrip('/')
        self.mediamtx_hls_port = _env_int('BE_MEDIAMTX_HLS_PORT', self.mediamtx_hls_port)
        self.hls_public_host = _env_str('BE_HLS_PUBLIC_HOST')

        self.db_path = _env_str('BE_DB_PATH', self.db_path) or self.db_path
        self.snapshot_dir = _env_str('BE_SNAPSHOT_DIR', self.snapshot_dir) or self.snapshot_dir
        self.video_dir = _env_str('BE_VIDEO_DIR', self.video_dir) or self.video_dir

        self.grab_buffer_frames = _env_int('BE_GRAB_BUFFER_FRAMES', self.grab_buffer_frames)
        self.grab_timeout_s = _env_float('BE_GRAB_TIMEOUT_S', self.grab_timeout_s)
        self.analyze_timeout_s = _env_float('BE_ANALYZE_TIMEOUT_S', self.analyze_timeout_s)
        self.video_transfer_enable = _env_bool('BE_VIDEO_TRANSFER_ENABLE', False)
        self.ffmpeg_bin = _env_str('FFMPEG_BIN')

        self.llm_enable = _env_bool('VP_LLM_ENABLE', True)
        self.default_video = _env_str('VP_DEFAULT_VIDEO')
        self.ollama_model = _env_str('VP_OLLAMA_MODEL', self.ollama_model) or self.ollama_model

    @classmethod
    def from_env(cls):
        settings = cls()
        settings.validate_for_startup()
        return settings

    # ------------------------------------------------------------------ 校验
    def validate_for_startup(self):
        """BE_ALGO_API_KEY 未设置时直接报错退出（文档 4.2）。"""
        if not self.algo_api_key:
            raise RuntimeError(
                'BE_ALGO_API_KEY 未设置：后端调用算法服务必须带 X-API-Key，'
                '请把它设成与算法服务的 ALGO_API_KEY 相同。')

    def startup_warnings(self):
        """不阻止启动、但值得打一条 ERROR 的配置问题。"""
        warnings = []
        if os.path.basename(os.path.normpath(self.snapshot_dir)) != 'snapshots':
            # backend/db/repo.py 的 update_event_analysis() 用 snapshots/{sid}/{folder}/1.jpg
            # 定位数据库行，backend/db/inspections.py 也按 snapshots/ 扫 .started_at，
            # 目录改名后 VLM 回填会找不到行。
            warnings.append(
                'BE_SNAPSHOT_DIR=%s 不是 snapshots：数据库里的 image_path 仍按 '
                'snapshots/ 写入，VLM 回填会找不到对应事件行。' % self.snapshot_dir)
        if self.hls_public_host and self.hls_public_host in ('127.0.0.1', 'localhost'):
            warnings.append('BE_HLS_PUBLIC_HOST 是回环地址：前后端不在同一台机器时浏览器连不上 HLS。')
        return warnings

    # ------------------------------------------------------------------ 路径
    def abs_path(self, path):
        if os.path.isabs(path):
            return path
        return os.path.join(self.root_dir, path)

    def snapshot_path(self, *parts):
        return os.path.join(self.abs_path(self.snapshot_dir), *parts)

    def video_path(self, *parts):
        return os.path.join(self.abs_path(self.video_dir), *parts)

    # ------------------------------------------------------------------ 地址换算
    def hls_url_for(self, publish_rtsp_url):
        """把推流地址换算成浏览器可播的 HLS 地址（文档 7.1 第 6 步）。

        rtsp://192.168.1.220:8554/live/abc → http://192.168.1.220:8888/live/abc/index.m3u8
        BE_HLS_PUBLIC_HOST 非空时替换主机名（浏览器那侧看到的主机可能不同）。
        """
        from urllib.parse import urlparse

        if not publish_rtsp_url:
            return ''
        parsed = urlparse(publish_rtsp_url)
        host = self.hls_public_host or parsed.hostname or '127.0.0.1'
        path = (parsed.path or '').rstrip('/')
        return 'http://%s:%d%s/index.m3u8' % (host, self.mediamtx_hls_port, path)

    def ws_url_for(self, job_id):
        base = self.algo_url
        if base.startswith('https://'):
            base = 'wss://' + base[len('https://'):]
        elif base.startswith('http://'):
            base = 'ws://' + base[len('http://'):]
        return '%s/v1/streams/%s/frames' % (base, job_id)
