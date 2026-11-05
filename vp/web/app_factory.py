"""
Flask + Socket.IO 应用工厂
"""

import logging
import os

from flask import Flask
from flask_socketio import SocketIO

from vp.logging_config import setup_logger
logger = setup_logger()

# 关闭 Flask 访问日志
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)


def create_app():
    # 基于 cwd（运行目录）确定项目根目录，最可靠
    root_dir = os.getcwd()

    # 前端是纯静态站（frontend/），直接挂在站点根路径：
    #   /index.html /snapshots.html /qa.html /css/* /js/* /lib/*
    app = Flask(
        __name__,
        static_folder=os.path.join(root_dir, 'frontend'),
        static_url_path='',
    )
    # 显式设置 root_path，确保 send_from_directory 等基于 root_path 正确解析
    app.root_path = root_dir
    app.config['SECRET_KEY'] = 'secret'

    socketio = SocketIO(app, async_mode='threading', cors_allowed_origins="*", ping_timeout=20)

    # 延迟导入避免循环依赖
    from vp.streaming import stream_service
    stream_service.set_socketio(socketio)

    # 注册路由（延迟导入）
    from vp.web import routes
    routes.register(app, socketio)

    # 初始化数据库（建表，已存在的表不受影响）
    from vp.db import init_db
    init_db()

    logger.info("Flask 应用创建完成")
    return app, socketio
