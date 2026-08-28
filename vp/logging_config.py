"""
日志配置模块 - 统一管理全局日志器
"""

import logging
import os
import sys


_log_base = os.path.dirname(os.path.abspath(__file__))

# 日志文件映射：模块前缀 -> (日志目录相对vp/, 日志文件名)
_MODULE_LOG_FILES = {
    'vp.llm': ('llm', 'vp_llm.log'),
    'vp.io': ('io', 'vp_io.log'),
    'vp.processors': ('processors', 'vp_processors.log'),
    'vp.streaming': ('streaming', 'vp_streaming.log'),
    'vp.tracker': ('tracker', 'vp_tracker.log'),
    'vp.utils': ('utils', 'vp_utils.log'),
    'vp.web': ('web', 'vp_web.log'),
    'vp': ('.', 'vp_main.log'),
}


def _get_module_log_file(logger_name: str) -> str:
    """根据logger名称找到对应的日志文件"""
    for prefix, (subdir, log_name) in _MODULE_LOG_FILES.items():
        if logger_name.startswith(prefix):
            result = os.path.join(_log_base, subdir, log_name)
            return result
    return os.path.join(_log_base, 'vp_main.log')


def setup_logger(name: str = None) -> logging.Logger:
    """
    工厂函数, 按模块创建独立 logger。

    Args:
        name: logger名称，默认使用调用模块的__name__

    Returns:
        配置好的 Logger 实例
    """
    if name is None:
        frame = sys._getframe(1)
        name = frame.f_globals.get('__name__', 'vp')

    log = logging.getLogger(name)
    log.setLevel(logging.DEBUG)
    log.propagate = False

    if log.handlers:
        return log

    # 控制台：INFO 及以上，彩色模块名
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter(
        '%(asctime)s - \033[36m%(name)s\033[0m - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))

    # 文件：按模块聚合
    log_path = _get_module_log_file(name)

    # 确保目录存在
    log_dir = os.path.dirname(log_path)
    if log_dir and not os.path.exists(log_dir):
        os.makedirs(log_dir, exist_ok=True)

    fh = logging.FileHandler(log_path, encoding='utf-8')
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))

    log.addHandler(ch)
    log.addHandler(fh)
    return log
