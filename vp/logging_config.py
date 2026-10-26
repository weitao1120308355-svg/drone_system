"""
日志配置模块 - 统一管理全局日志器
"""

import logging
import os
import sys
from logging.handlers import TimedRotatingFileHandler


_log_base = os.path.dirname(os.path.abspath(__file__))

_MODULE_LOG_FILES = {
    'vp.llm': ('llm', 'vp_llm.log'),
    'vp.io': ('io', 'vp_io.log'),
    'vp.processors': ('processors', 'vp_processors.log'),
    'vp.streaming': ('streaming', 'vp_streaming.log'),
    'vp.tracker': ('tracker', 'vp_tracker.log'),
    'vp.utils': ('utils', 'vp_utils.log'),
    'vp.web': ('web', 'vp_web.log'),
    'vp.locate': ('locate', 'vp_locate.log'),   # mock 遥测/经纬度换算的独立日志
    'vp': ('.', 'vp_main.log'),
}

# 按物理文件路径缓存 handler，确保同一个日志文件只被打开/管理一次，
# 避免多个模块同名前缀（如多个 vp.streaming.* 子模块）各自创建 handler 抢同一个文件句柄
_file_handler_cache = {}


def _get_module_log_file(logger_name: str) -> str:
    for prefix, (subdir, log_name) in _MODULE_LOG_FILES.items():
        if logger_name.startswith(prefix):
            return os.path.join(_log_base, subdir, log_name)
    return os.path.join(_log_base, 'vp_main.log')


def _get_file_handler(log_path: str) -> logging.Handler:
    if log_path in _file_handler_cache:
        return _file_handler_cache[log_path]

    log_dir = os.path.dirname(log_path)
    if log_dir and not os.path.exists(log_dir):
        os.makedirs(log_dir, exist_ok=True)

    fh = TimedRotatingFileHandler(
        log_path,
        when='midnight',
        interval=1,
        backupCount=14,
        encoding='utf-8',
    )
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))
    _file_handler_cache[log_path] = fh
    return fh


def setup_logger(name: str = None) -> logging.Logger:
    if name is None:
        frame = sys._getframe(1)
        name = frame.f_globals.get('__name__', 'vp')

    log = logging.getLogger(name)
    log.setLevel(logging.DEBUG)
    log.propagate = False

    if log.handlers:
        return log

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter(
        '%(asctime)s - \033[36m%(name)s\033[0m - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))

    log_path = _get_module_log_file(name)
    fh = _get_file_handler(log_path)  # 复用同一文件的 handler，而不是每个 logger 各建一个

    log.addHandler(ch)
    log.addHandler(fh)
    return log