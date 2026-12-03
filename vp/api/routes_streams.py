"""6.1 ~ 6.5：任务的启动、查询、停止与遥测。全部同步 def（FastAPI 放线程池执行）。"""

from fastapi import APIRouter, Depends, Header, Request, Response, status

from vp.api import errors
from vp.api.schemas import (
    StreamAccepted, StreamCreate, StreamDeleteResponse, StreamDetail,
    StreamListResponse, StreamSummary, TelemetryUpdate,
)

router = APIRouter()


def require_key(request: Request, x_api_key: str = Header(default=None, alias="X-API-Key")):
    """4.2 鉴权：密钥缺失或不匹配一律 401；ALGO_API_KEY 未配置时同样拒绝。"""
    settings = request.app.state.settings
    if not settings.api_key or x_api_key != settings.api_key:
        raise errors.unauthorized()


@router.post("/v1/streams", response_model=StreamAccepted, status_code=status.HTTP_202_ACCEPTED,
             dependencies=[Depends(require_key)])
def create_stream(body: StreamCreate, request: Request):
    if not body.rtsp_url or not body.rtsp_url.strip():
        raise errors.bad_request("缺少 rtsp_url", body.job_id)
    svc = request.app.state.svc
    rec = svc.create_job(body)
    return StreamAccepted(job_id=rec.job_id, state=rec.state, generation=rec.generation)


@router.get("/v1/streams", response_model=StreamListResponse, dependencies=[Depends(require_key)])
def list_streams(request: Request):
    svc = request.app.state.svc
    return StreamListResponse(streams=[StreamSummary(**rec.summary()) for rec in svc.registry.list()])


@router.get("/v1/streams/{job_id}", response_model=StreamDetail, dependencies=[Depends(require_key)])
def get_stream(job_id: str, request: Request):
    svc = request.app.state.svc
    rec = svc.registry.get(job_id)
    if rec is None:
        raise errors.job_not_found(job_id)
    return StreamDetail(**rec.detail())


@router.delete("/v1/streams/{job_id}", response_model=StreamDeleteResponse,
               dependencies=[Depends(require_key)])
def delete_stream(job_id: str, request: Request, response: Response):
    svc = request.app.state.svc
    rec = svc.stop_job(job_id)
    if not rec.is_terminal:
        # 10 秒内没退完：202，最终结果靠回调 / 查询获知
        response.status_code = status.HTTP_202_ACCEPTED
    return StreamDeleteResponse(**rec.delete_view())


@router.post("/v1/streams/{job_id}/telemetry", status_code=status.HTTP_204_NO_CONTENT,
             dependencies=[Depends(require_key)])
def push_telemetry(job_id: str, body: TelemetryUpdate, request: Request):
    payload = body.as_payload()
    if not payload:
        raise errors.bad_request("至少提供一个遥测字段", job_id)
    svc = request.app.state.svc
    svc.telemetry(job_id, payload)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
