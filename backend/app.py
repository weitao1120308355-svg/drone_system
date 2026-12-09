"""后端服务应用工厂。

从 vp/web/app_factory.py 整体搬，改动只有三处（文档 5.2）：
1. 不再 set_socketio(stream_service)，改为创建 JobManager / AlgoClient / AnalysisWorker；
2. atexit 从 stream_service.shutdown 改为 job_manager.shutdown_all；
3. init_db() 保留，但数据库路径必须在 adapters.database 真正导入 vp.db 之前
   由 VP_DB_PATH 决定（见 create_app 第一行）。

必须原样保留：静态目录指向 frontend/、Cache-Control: no-store、
SocketIO(threading, cors=*)、werkzeug websocket 垫片。
"""

import atexit
import logging
import os

from flask import Flask
from flask_socketio import SocketIO

from backend.analysis.worker import AnalysisWorker
from backend.algo.client import AlgoClient
from backend.streaming.manager import JobManager
from backend.api.ws_shim import WerkzeugWebSocketShim
from backend.adapters import database as dbapi
from backend.adapters import media
from backend.adapters.logging import setup_logger

logger = setup_logger(__name__)

# 关闭 Flask 访问日志
logging.getLogger('werkzeug').setLevel(logging.ERROR)


def create_app(settings):
    # vp/db/database.py 在 import 时就按 VP_DB_PATH 建好引擎，必须先生效
    os.environ['VP_DB_PATH'] = settings.db_path

    # 本机流媒体服务（本地联调用）：VP_MEDIAMTX_AUTOSTART=1 才拉起，默认不动
    media.ensure_mediamtx_started()

    app = Flask(
        __name__,
        static_folder=os.path.join(settings.root_dir, 'frontend'),
        static_url_path='',
    )
    # 显式设置 root_path，确保 send_from_directory 等基于 root_path 正确解析
    app.root_path = settings.root_dir
    app.config['SECRET_KEY'] = 'secret'

    socketio = SocketIO(app, async_mode='threading', cors_allowed_origins='*', ping_timeout=20)

    for warning in settings.startup_warnings():
        logger.error('[配置] %s', warning)

    # ---- 业务对象：算法客户端 → 任务管理 → 分析线程 ----
    algo = AlgoClient(settings)
    analysis = AnalysisWorker(settings, algo, socketio)
    jobs = JobManager(settings, socketio, algo, analysis)
    analysis.set_frame_id_lookup(jobs.frame_id_of)
    algo.bind(
        on_frame=jobs.on_algo_frame,
        on_reset=jobs.on_algo_reset,
        on_state=jobs.on_algo_state,
        is_active=jobs.is_active,
    )

    # ---- 路由 ----
    from backend.api import routes
    routes.register(app, socketio, settings, jobs, algo)

    # websocket 收尾兼容（werkzeug 3.1 下协议边界问题，详见 ws_shim 注释）
    app.wsgi_app = WerkzeugWebSocketShim(app.wsgi_app)

    # ---- 数据库（建表，已存在的表不受影响） ----
    dbapi.init_db()

    # ---- 后台线程 ----
    algo.start()
    analysis.start()

    # ---- 退出清理 ----
    atexit.register(_shutdown, jobs, algo, analysis)

    app.extensions['backend'] = {'jobs': jobs, 'algo': algo, 'analysis': analysis}
    logger.info('Flask 应用创建完成（端口 %d，算法服务 %s）', settings.port, settings.algo_url)
    return app, socketio


def _shutdown(jobs, algo, analysis):
    if jobs is not None:
        try:
            jobs.shutdown_all()
        except Exception as exc:
            logger.error('退出时停止活动流失败: %s', exc)
    if analysis is not None:
        try:
            analysis.stop()
        except Exception:
            pass
    if algo is not None:
        try:
            algo.shutdown()
        except Exception:
            pass
    logger.info('后端服务已退出')
