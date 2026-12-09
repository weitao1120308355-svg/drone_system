"""
FastAPI 应用工厂。

约束（2.3）：只能以单进程运行（uvicorn workers=1）。
"""

import atexit
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from vp.api.config import API_VERSION, FRAME_SCHEMA, SERVICE_VERSION, Settings
from vp.api.errors import ApiError
from vp.api.manager import AlgoService
from vp.logging_config import setup_logger

logger = setup_logger()

DESCRIPTION = """无人机视频流视觉算法服务。

只做三件事：推理、逐帧输出 items_info、把画好框的视频推到外部流媒体服务器。
不判断事件、不存图片、不写业务库、不内置流媒体服务器。
"""


def create_app(settings: Settings = None) -> FastAPI:
    settings = settings or Settings.from_env()
    service = AlgoService(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service.start()
        try:
            yield
        finally:
            service.shutdown()

    app = FastAPI(
        title="无人机视觉算法服务",
        version=SERVICE_VERSION,
        description=DESCRIPTION,
        docs_url="/docs",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.svc = service
    app.state.api_version = API_VERSION
    app.state.frame_schema = FRAME_SCHEMA

    @app.exception_handler(ApiError)
    async def _api_error_handler(request: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status, content=exc.body())

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, exc: Exception):
        logger.exception("未处理异常: %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={
            'code': 'INTERNAL_ERROR', 'message': str(exc), 'job_id': None,
        })

    from vp.api import routes_frames, routes_misc, routes_streams
    app.include_router(routes_streams.router, tags=['streams'])
    app.include_router(routes_frames.router, tags=['frames'])
    app.include_router(routes_misc.router, tags=['misc'])

    # 启动配置体检：缺 key / 缺推流地址只报警，不阻止启动（行为由文档 4.2 规定）
    for problem in settings.validate_for_startup():
        logger.error("[配置] %s", problem)

    # Ctrl+C / uvicorn 退出时也要收掉 worker 与 OCR 子进程，避免孤儿进程占显存
    atexit.register(service.shutdown)

    logger.info("算法服务应用已创建 (api=%s frame_schema=%s)", API_VERSION, FRAME_SCHEMA)
    return app


app = None


def get_asgi_app() -> FastAPI:
    """uvicorn 直接调用时用（避免 import 时就拉起进程池）。"""
    global app
    if app is None:
        app = create_app()
    return app
