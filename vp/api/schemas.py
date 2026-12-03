"""全部请求/响应模型。字段与 docs/算法服务接口.md 第 6、7 章一一对应。"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


# ----------------------------------------------------------------- 错误
class ErrorBody(BaseModel):
    code: str
    message: str
    job_id: Optional[str] = None


# ----------------------------------------------------------------- 6.1 启动任务
class StreamCreate(BaseModel):
    # rtsp_url 故意不设为必填：缺它要返回 400 BAD_REQUEST，而不是 FastAPI 的 422
    rtsp_url: Optional[str] = Field(default=None, description="输入流地址或本地文件路径")
    job_id: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    stream_key: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9_/-]{1,128}$")
    zoom_factor: int = Field(default=8, ge=1, le=60)
    height_bias: float = Field(default=12.0, ge=-500, le=500)
    device_id: str = Field(default="001", max_length=64)
    task_name: str = Field(default="", max_length=128, description="仅展示用，算法不解析")
    enable_ocr: bool = True
    callback_url: Optional[str] = None


class StreamAccepted(BaseModel):
    job_id: str
    state: str
    generation: Optional[str] = None


# ----------------------------------------------------------------- 6.2 / 6.3 查询
class StreamSummary(BaseModel):
    job_id: str
    state: str
    fps: Optional[float] = None
    last_frame_id: Optional[int] = None
    worker_idx: Optional[int] = None
    started_at: Optional[str] = None


class StreamListResponse(BaseModel):
    streams: List[StreamSummary]


class PublishInfo(BaseModel):
    stream_key: str
    rtsp_url: str


class StreamDetail(BaseModel):
    job_id: str
    state: str
    rtsp_url: str
    stream_key: str
    publish: PublishInfo
    generation: Optional[str] = None
    fps: int
    measured_fps: Optional[float] = None
    last_frame_id: int = 0
    started_at: Optional[str] = None
    first_frame_at: Optional[str] = None
    worker_idx: Optional[int] = None
    zoom_factor: int = 8
    device_id: str = "001"


class StreamDeleteResponse(BaseModel):
    job_id: str
    state: str
    duration_s: Optional[float] = None
    last_frame_id: Optional[int] = None


# ----------------------------------------------------------------- 6.5 遥测
class TelemetryUpdate(BaseModel):
    lat: Optional[float] = Field(default=None, ge=-90, le=90)
    lon: Optional[float] = Field(default=None, ge=-180, le=180)
    alt: Optional[float] = None
    heading: Optional[float] = None
    horizontalSpeed: Optional[float] = None
    pitchAngle: Optional[float] = None
    gPitch: Optional[float] = None
    relativeAltitude: Optional[float] = None
    zoom: Optional[float] = None
    totalZoom: Optional[float] = None

    def as_payload(self) -> Dict[str, Any]:
        return {k: v for k, v in self.model_dump().items() if v is not None}


# ----------------------------------------------------------------- 6.7 推理
class AnalyzeRequest(BaseModel):
    images: List[str] = Field(min_length=1, max_length=8)
    context: Optional[Dict[str, Any]] = None
    template: Optional[str] = None
    prompt: Optional[str] = None
    async_: bool = Field(default=False, alias='async')

    model_config = {"populate_by_name": True}


class AnalyzeResponse(BaseModel):
    task_id: str
    is_real: Optional[bool] = None
    analysis_confidence: Optional[str] = None
    severity: Optional[str] = None
    summary: Optional[str] = None
    raw_markdown: str


# ----------------------------------------------------------------- 6.8 / 6.9 元信息
class HealthResponse(BaseModel):
    status: str
    uptime_s: float
    active_streams: int
    max_streams: int
    worker_procs: int
    workers_alive: int
    workers_ready: int
    vram_free_mb: Optional[int] = None
    queue_backlog: Optional[int] = None
    llm_enabled: bool


class OcrCapability(BaseModel):
    enabled: bool


class LlmCapability(BaseModel):
    enabled: bool
    model: Optional[str] = None
    timeout_s: int


class CapabilitiesResponse(BaseModel):
    version: str
    api_version: str
    frame_schema: str
    max_streams: int
    fps: int
    categories: List[str]
    ocr: OcrCapability
    llm: LlmCapability
