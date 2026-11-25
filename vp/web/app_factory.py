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


class _WerkzeugWebSocketShim:
    """werkzeug 3.1 + engineio(threading) 的 websocket 收尾兼容垫片。

    背景：engineio 的 SimpleWebSocketWSGI 直接把 environ['werkzeug.socket'] 交给
    simple-websocket 收发，从不调用 WSGI 的 start_response。werkzeug 3.1 的
    WSGIRequestHandler.execute() 在应用迭代结束后会执行 `if not headers_sent:
    write(b"")`，而 write() 里 `assert status_set is not None` —— 于是**客户端一断开**
    就抛 `AssertionError: write() before start_response`，并打印一大段
    "Error on request"（连接期间数据其实完全正常，纯噪音 + 可能被客户端当成异常断开）。

    做法：websocket 请求的 app 返回后（此时 websocket 已结束），如果应用始终没调用
    start_response，就补一次 101，让 werkzeug 的收尾写入走正常路径；此时连接已断开，
    写入失败会被 werkzeug 的 connection_dropped 分支静默处理，不会污染 websocket 数据。
    """

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        is_ws = (environ.get('HTTP_UPGRADE', '').lower() == 'websocket'
                 and 'werkzeug.socket' in environ)
        if not is_ws:
            return self.app(environ, start_response)

        called = []

        def _shim_start_response(status, headers, exc_info=None):
            called.append(True)
            return start_response(status, headers, exc_info)

        try:
            return self.app(environ, _shim_start_response)
        finally:
            if not called:
                try:
                    start_response('101 Switching Protocols', [
                        ('Upgrade', 'websocket'),
                        ('Connection', 'Upgrade'),
                    ])
                except Exception:
                    pass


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

    # 本机流媒体服务（本地联调用）：VP_MEDIAMTX_AUTOSTART=1 才拉起，默认不动。
    # 线上已有独立流媒体服务器，这里保持关闭；只在 start.local.ps1 里打开。
    from vp.runtime import mediamtx
    mediamtx.ensure_started()

    # 延迟导入避免循环依赖
    from vp.streaming import stream_service
    stream_service.set_socketio(socketio)   # 多进程模式下这里会拉起 worker 进程池

    # 退出时优雅关闭 worker 进程
    import atexit
    atexit.register(stream_service.shutdown)

    # 注册路由（延迟导入）
    from vp.web import routes
    routes.register(app, socketio)

    # websocket 收尾兼容（werkzeug 3.1 下协议边界问题，详见类注释）
    app.wsgi_app = _WerkzeugWebSocketShim(app.wsgi_app)

    # 初始化数据库（建表，已存在的表不受影响）
    from vp.db import init_db
    init_db()

    logger.info("Flask 应用创建完成")
    return app, socketio
