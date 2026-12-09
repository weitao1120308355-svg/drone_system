"""
后端日志配置 - 统一管理全局日志器

后端是单进程服务，所有日志写 `logs/backend.log`，按天轮转、保留 14 天。
算法的日志由算法服务自己管（`vp/logging_config.py`），两边互不影响，
也不再共用同一份配置。

用法：
    from backend.core.logging import configure_process_logging, setup_logger
    configure_process_logging('backend')
    logger = setup_logger(__name__)
"""

import logging
import os
import sys
import time
from logging.handlers import TimedRotatingFileHandler


_log_base = os.path.dirname(os.path.abspath(__file__))          # backend/core
_project_root = os.path.dirname(os.path.dirname(_log_base))     # 项目根

# 日志文件标签：默认 'backend'。留成变量是为了测试或多实例时能换文件名，
# 比如 `configure_process_logging('backend-2')` → logs/backend-2.log。
_proc_tag = 'backend'


class _SafeTimedRotatingFileHandler(TimedRotatingFileHandler):
    """轮转失败时不抛异常、不刷屏（Windows 文件被占用场景）。

    TimedRotatingFileHandler.doRollover 里 os.rename 失败会把 OSError 抛给
    logging.emit；logging 默认 raiseExceptions=True，于是**每写一条日志**都要
    打印一次完整 traceback（一次 60+ 行），日志量瞬间放大几十倍，真正的问题
    被淹没。这里吞掉 OSError：FileHandler.emit 下一条日志会自动重新打开文件
    继续追加，等占用文件的进程退出后轮转自然重试成功。
    """

    _rollover_warned_at = 0.0
    _rollover_warn_every = 300.0  # 同一个 handler 最多 5 分钟提示一次

    def doRollover(self):
        try:
            super().doRollover()
        except OSError as e:
            now = time.time()
            if now - self._rollover_warned_at > self._rollover_warn_every:
                self._rollover_warned_at = now
                # 直接写 stderr：用 logger 会递归触发同一套 handler
                try:
                    sys.stderr.write(
                        "[logging] 日志轮转失败(文件可能被其他进程占用): %s -> %s; "
                        "继续追加写入，稍后自动重试\n" % (self.baseFilename, e))
                except Exception:
                    pass


# 按物理文件路径缓存 handler，确保同一个日志文件只被打开一次
_file_handler_cache = {}


# 默认日志级别：INFO。
# 现场排障需要时用 VP_LOG_LEVEL=DEBUG 打开。
_DEFAULT_LEVEL_NAME = os.getenv('VP_LOG_LEVEL', 'INFO').strip().upper()
_LEVEL = getattr(logging, _DEFAULT_LEVEL_NAME, logging.INFO)


def _log_file_path() -> str:
    """日志文件固定是项目根的 logs/<tag>.log，不写进代码目录。"""
    return os.path.join(_project_root, 'logs', '%s.log' % _proc_tag)


def _get_file_handler(log_path: str) -> logging.Handler:
    if log_path in _file_handler_cache:
        return _file_handler_cache[log_path]

    log_dir = os.path.dirname(log_path)
    if log_dir and not os.path.exists(log_dir):
        os.makedirs(log_dir, exist_ok=True)

    fh = _SafeTimedRotatingFileHandler(
        log_path,
        when='midnight',
        interval=1,
        backupCount=14,
        encoding='utf-8',
    )
    fh.setLevel(_LEVEL)
    fh.setFormatter(logging.Formatter(
        '%(asctime)s - %(name)s - %(levelname)s - [%(filename)s:%(lineno)d] - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))
    _file_handler_cache[log_path] = fh
    return fh


def setup_logger(name: str = None) -> logging.Logger:
    if name is None:
        frame = sys._getframe(1)
        name = frame.f_globals.get('__name__', 'backend')

    log = logging.getLogger(name)
    log.setLevel(_LEVEL)
    log.propagate = False

    if log.handlers:
        return log

    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(logging.Formatter(
        '%(asctime)s - \033[36m%(name)s\033[0m - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))

    log_path = _log_file_path()
    fh = _get_file_handler(log_path)  # 复用同一文件的 handler，而不是每个 logger 各建一个

    log.addHandler(ch)
    log.addHandler(fh)
    return log


def configure_process_logging(tag: str) -> None:
    """把后端进程的日志统一落到 logs/<tag>.log（入口第一件事就该调它）。

    后端是单进程，但仍然需要在"有任何模块 import 之前"确定文件名：
    先调本函数，之后创建的 logger 都会直接写这个文件；已经建好的 logger 会把
    FileHandler 换成新文件的 handler（控制台 handler 保留）。
    """
    global _proc_tag
    tag = str(tag or '').strip()
    if not tag:
        return
    _proc_tag = tag
    _file_handler_cache.clear()

    target_path = _log_file_path()
    new_fh = _get_file_handler(target_path)

    for log in list(logging.Logger.manager.loggerDict.values()):
        if not isinstance(log, logging.Logger):
            continue
        if not log.name.startswith('backend'):
            continue
        replaced = False
        for h in list(log.handlers):
            if isinstance(h, logging.FileHandler):
                log.removeHandler(h)
                try:
                    h.close()
                except Exception:
                    pass
            else:
                replaced = True  # 已有控制台 handler
        if not replaced:
            ch = logging.StreamHandler()
            ch.setLevel(logging.INFO)
            ch.setFormatter(logging.Formatter(
                '%(asctime)s - \033[36m%(name)s\033[0m - %(levelname)s - %(message)s',
                datefmt='%Y-%m-%d %H:%M:%S'
            ))
            log.addHandler(ch)
        log.addHandler(new_fh)