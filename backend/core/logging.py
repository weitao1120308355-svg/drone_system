"""
日志配置模块 - 统一管理全局日志器

本文件是 `vp/logging_config.py` 的后端副本：后端不再 import vp，日志规则由自己维护。
两份实现只在"日志根目录"和"模块→文件名映射"上不同，其余轮转与容错逻辑一致。
"""

import logging
import os
import sys
import time
from logging.handlers import TimedRotatingFileHandler


_log_base = os.path.dirname(os.path.abspath(__file__))          # backend/core
_project_root = os.path.dirname(os.path.dirname(_log_base))     # 项目根

# 当前进程的日志文件标签：空 = master（保持原有"按模块分文件"）；
# 非空 = 子进程（worker / OCR），所有日志集中写到 logs/<tag>.log。
# 背景：多进程共享同一个日志文件时，Windows 上任何进程都无法 rename 它，
# 每日轮转必然 PermissionError，且会把每条日志膨胀成几十行 traceback。
_proc_tag = ''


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


_MODULE_LOG_FILES = {
    'backend.api': 'backend_api.log',
    'backend.streaming': 'backend_streaming.log',
    'backend.capture': 'backend_capture.log',
    'backend.events': 'backend_events.log',
    'backend.analysis': 'backend_analysis.log',
    'backend.algo': 'backend_algo.log',
    'backend.db': 'backend_db.log',
    'backend.llm': 'backend_llm.log',
    'backend.core': 'backend_core.log',
    'backend': 'backend.log',
}

# 按物理文件路径缓存 handler,确保同一个日志文件只被打开/管理一次,
# 避免多个模块同名前缀（如多个 vp.streaming.* 子模块）各自创建 handler 抢同一个文件句柄
_file_handler_cache = {}


# 默认日志级别：INFO。
# 之前在代码里硬编码了 DEBUG,而每帧每路都会打好几行 debug（捕获/推理/跟踪/绘制/写盘/编码）,
# 5 路并发时约 3000+ 行/秒的同步写盘 + handler 锁竞争,会直接拖慢处理线程。
# 现场排障需要时用 VP_LOG_LEVEL=DEBUG 打开。
_DEFAULT_LEVEL_NAME = os.getenv('VP_LOG_LEVEL', 'INFO').strip().upper()
_LEVEL = getattr(logging, _DEFAULT_LEVEL_NAME, logging.INFO)


def _get_module_log_file(logger_name: str) -> str:
    """所有日志统一放项目根的 logs/，不写进代码目录。"""
    log_dir = os.path.join(_project_root, 'logs')
    if _proc_tag:
        # 子进程：所有模块日志集中到一个独立文件，避免与其他进程抢同一文件
        return os.path.join(log_dir, '%s.log' % _proc_tag)
    for prefix, log_name in _MODULE_LOG_FILES.items():
        if logger_name.startswith(prefix):
            return os.path.join(log_dir, log_name)
    return os.path.join(log_dir, 'backend.log')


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

    log_path = _get_module_log_file(name)
    fh = _get_file_handler(log_path)  # 复用同一文件的 handler,而不是每个 logger 各建一个

    log.addHandler(ch)
    log.addHandler(fh)
    return log


def configure_process_logging(tag: str) -> None:
    """把当前进程的日志重定向到 logs/<tag>.log（worker / OCR 子进程启动时调用）。

    为什么需要：master + 多个 worker 进程共享同一批 vp_*.log 时，Windows 不允许
    rename 被其他进程打开的文件，每日轮转必然 WinError 32（曾导致每条日志都刷
    一次 traceback）。子进程改用独立文件后，每个文件只有一个写者，轮转正常。

    实现：清空路径缓存 -> 遍历已创建的 logger，把 FileHandler 换成新文件的
    handler（控制台 handler 保留）。之后新创建的 logger 走 _proc_tag 分支。
    """
    global _proc_tag
    tag = str(tag or '').strip()
    if not tag:
        return
    _proc_tag = tag
    _file_handler_cache.clear()

    target_path = os.path.join(_project_root, 'logs', '%s.log' % tag)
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