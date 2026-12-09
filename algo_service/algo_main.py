"""
算法服务入口。

启动：python algo_main.py

注意（2.3）：只能单进程（uvicorn workers=1）。worker 池在进程内自己管理，
多副本会让推理进程数和显存占用成倍增加。
"""

import os


def main():
    # 日志先切到 logs/algo-api.log，再导入其他模块（之后的 vp.* logger 都跟这个文件）
    from vp.logging_config import configure_process_logging

    configure_process_logging('algo-api')

    from vp.logging_config import setup_logger

    logger = setup_logger()

    # 相对路径固定：fonts/msyh.ttc（画框字体）和 bytetrack.yaml（跟踪参数）
    # 都按当前工作目录查找，从别的目录启动会静默回退到系统字体或默认参数。
    root_dir = os.path.dirname(os.path.abspath(__file__))
    if os.path.abspath(os.getcwd()) != root_dir:
        logger.info('切换工作目录到算法服务根目录: %s', root_dir)
        os.chdir(root_dir)

    # worker 进程据此切换输出通道（spawn 会继承环境变量）
    os.environ['VP_OUTPUT_MODE'] = 'algo'

    from vp.api.app import create_app
    from vp.api.config import Settings

    settings = Settings.from_env()
    problems = settings.validate_for_startup()
    for problem in problems:
        logger.error("[配置] %s", problem)

    app = create_app(settings)

    import uvicorn

    logger.info("算法服务启动: %s:%d (单进程)", settings.host, settings.port)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        workers=1,          # 硬性要求：API 进程只能有一个
        log_level=os.getenv('ALGO_LOG_LEVEL', 'info'),
        access_log=False,
    )


if __name__ == '__main__':
    main()
