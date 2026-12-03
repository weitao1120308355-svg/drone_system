"""6.7 ~ 6.9：LLM 推理、健康检查、能力元信息。"""

import threading
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from vp.api import errors
from vp.api.routes_streams import require_key
from vp.api.schemas import AnalyzeRequest, AnalyzeResponse, CapabilitiesResponse, HealthResponse
from vp.llm.client import LLMBusy, LLMTimeout
from vp.logging_config import setup_logger

logger = setup_logger()

router = APIRouter()


@router.post("/v1/analyze", response_model=AnalyzeResponse, dependencies=[Depends(require_key)])
def analyze(body: AnalyzeRequest, request: Request):
    svc = request.app.state.svc
    client = svc.llm
    if client is None:
        raise errors.llm_disabled()
    if not body.template and not body.prompt:
        raise errors.bad_request("template 与 prompt 至少给一个")

    task_id = "ana-" + uuid.uuid4().hex[:12]

    # 异步：立即 202，结果通过该 job 的回调地址以 analyze.done 发出
    if body.async_:
        job_id = (body.context or {}).get('job_id')
        rec = svc.registry.get(job_id) if job_id else None
        callback_url = rec.callback_url if rec is not None else None
        if not callback_url:
            logger.warning("async=true 但找不到可用的 callback_url (job_id=%s), 结果无处投递", job_id)

        def _run():
            try:
                result = client.analyze(body.images, body.context, body.template, body.prompt)
                if callback_url:
                    svc.callback.send(callback_url, 'analyze.done', job_id, {'task_id': task_id, **result})
            except Exception as e:
                logger.warning("异步分析失败: task_id=%s err=%s", task_id, e)

        threading.Thread(target=_run, daemon=True, name=f"analyze-{task_id}").start()
        return JSONResponse(status_code=202, content={'task_id': task_id, 'state': 'pending'})

    try:
        result = client.analyze(body.images, body.context, body.template, body.prompt)
    except LLMTimeout:
        raise errors.llm_timeout()
    except LLMBusy:
        raise errors.llm_timeout()
    except ValueError as e:
        raise errors.bad_request(str(e))
    return AnalyzeResponse(task_id=task_id, **result)


@router.get("/v1/health", response_model=HealthResponse, dependencies=[Depends(require_key)])
def health(request: Request):
    return HealthResponse(**request.app.state.svc.health())


@router.get("/v1/capabilities", response_model=CapabilitiesResponse,
            dependencies=[Depends(require_key)])
def capabilities(request: Request):
    return CapabilitiesResponse(**request.app.state.svc.capabilities())
