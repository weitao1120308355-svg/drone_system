"""后端服务入口。

启动：python backend_main.py

硬性约束（文档 5.1）：
- 单进程运行（socketio.run 一把梭，不要用 gunicorn/多 worker）；
- 进程里不加载 YOLO/torch，启动后打印一次 'torch' in sys.modules，必须是 False。
"""

import os
import sys


def main():
    # 1. 日志先切到 logs/backend.log，再导入其他模块（之后的 logger 都跟这个文件）
    from backend.core.logging import configure_process_logging, setup_logger

    configure_process_logging('backend')
    logger = setup_logger('backend')

    # 2. 相对根目录固定，避免从别的目录启动时 snapshots/、prompt_template/ 全找不到
    root_dir = os.path.dirname(os.path.abspath(__file__))
    if os.path.abspath(os.getcwd()) != root_dir:
        logger.info('切换工作目录到项目根目录: %s', root_dir)
        os.chdir(root_dir)

    # 3. 读配置；BE_ALGO_API_KEY 未设置直接退出
    from backend.config import Settings

    try:
        settings = Settings.from_env()
    except RuntimeError as exc:
        logger.error('[配置] %s', exc)
        sys.exit(2)

    # backend.db 在 import 时就建引擎，路径必须先落地
    os.environ['VP_DB_PATH'] = settings.db_path

    # 4. 建应用，后台线程在 create_app 里启动
    from backend.app import create_app

    app, socketio = create_app(settings)

    # 5. 自查：后端进程不允许加载 torch（文档 3.2），也不允许加载 vp 包
    torch_loaded = 'torch' in sys.modules
    logger.info("'torch' in sys.modules = %s", torch_loaded)
    if torch_loaded:
        logger.error('后端进程意外加载了 torch：检查是否有 import 越界')

    vp_modules = sorted(m for m in sys.modules if m == 'vp' or m.startswith('vp.'))
    logger.info("'vp' in sys.modules = %s%s", bool(vp_modules),
                ('  越界模块: %s' % vp_modules) if vp_modules else '')
    if vp_modules:
        logger.error('后端进程意外加载了 vp 包：两个服务应当零依赖，检查 import')

    logger.info('后端服务启动: %s:%d → http://127.0.0.1:%d',
                settings.host, settings.port, settings.port)
    logger.info('算法服务: %s  流媒体: %s  HLS 端口: %d',
                settings.algo_url, settings.mediamtx_rtsp, settings.mediamtx_hls_port)
    logger.info('数据库: %s  截图: %s  录像: %s',
                settings.abs_path(settings.db_path),
                settings.abs_path(settings.snapshot_dir),
                settings.abs_path(settings.video_dir))

    try:
        socketio.run(app, host=settings.host, port=settings.port,
                     debug=False, allow_unsafe_werkzeug=True)
    except KeyboardInterrupt:
        logger.info('收到 Ctrl+C，正在退出')
    finally:
        # atexit 里已注册清理；这里再触发一次，保证 Ctrl+C 立即生效
        from backend.app import _shutdown
        bundle = app.extensions.get('backend', {})
        _shutdown(bundle.get('jobs'), bundle.get('algo'), bundle.get('analysis'))


if __name__ == '__main__':
    main()
