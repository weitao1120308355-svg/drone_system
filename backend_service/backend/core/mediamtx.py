"""
mediamtx - 本机流媒体服务（MediaMTX）的按需自启动

本文件是 `vp/runtime/mediamtx.py` 的后端副本：后端不再 import vp。
两边的行为约定一致——默认关闭、端口已占用就跳过、只回收自己拉起的进程。
因为都靠"端口是否在监听"判断，两个服务同时开着也不会重复拉起。

背景：
  线上有一台独立的流媒体服务器（RTSP 8554 收流、HLS 8888 分发），
  本机没有。本地联调前端 HLS 播放时，必须有人在 8554 上接住 FFmpeg 的推流，
  否则前端一直黑屏、日志只留下 "HLS 播放列表 5s 内仍不可读"。
  手动开一个 mediamtx.exe 当然可以，但每次重启服务都得记得开一次，
  忘了就是白测一轮。

开关（建议只写在 start.local.ps1 里，服务器上不要开）：
  VP_MEDIAMTX_AUTOSTART   1/true/on 时启动；**默认关闭**
  VP_MEDIAMTX_BIN         mediamtx.exe 的完整路径；不填则尝试 PATH 里的 mediamtx
  VP_MEDIAMTX_START_TIMEOUT  等待端口就绪的秒数，默认 10
  MEDIAMTX_RTSP           推流目标（既有变量），用于判断"该不该起、起没起来"

行为约定：
  * 默认关闭：线上已有流媒体服务器，绝不能在这里再拉一个抢 8554。
  * 端口已在监听（自己手动开的、或指到线上机器）就直接跳过，不抢端口、不杀别人的进程。
  * 只回收自己拉起来的那个进程，服务退出时一并清理，不留孤儿。
  * 和 VP_STREAM_SINK 互不干扰：SINK=null 是"根本不推流"，AUTOSTART 只管"要不要起服务"。
"""

import atexit
import os
import shutil
import socket
import subprocess
import threading
import time
from urllib.parse import urlparse

from backend.core.logging import setup_logger
logger = setup_logger()

_TRUE = {'1', 'true', 'yes', 'on', 'enable', 'enabled'}

_PROC = None
_LOGF = None
_LOCK = threading.Lock()


def _enabled():
    return os.getenv('VP_MEDIAMTX_AUTOSTART', '0').strip().lower() in _TRUE


def _target():
    """从 MEDIAMTX_RTSP 里取出要探测的 host/port（默认 127.0.0.1:8554）。"""
    url = os.getenv('MEDIAMTX_RTSP', 'rtsp://127.0.0.1:8554/live')
    try:
        parsed = urlparse(url)
        return (parsed.hostname or '127.0.0.1'), (parsed.port or 8554)
    except ValueError:
        return '127.0.0.1', 8554


def _port_open(host, port, timeout=0.3):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _resolve_exe():
    exe = os.getenv('VP_MEDIAMTX_BIN', '').strip().strip('"')
    if exe:
        return exe if os.path.isfile(exe) else None
    return shutil.which('mediamtx')


def ensure_started():
    """按环境变量决定是否拉起本机 MediaMTX。返回 True 表示 8554 上确实有服务在听。"""
    global _PROC, _LOGF
    if not _enabled():
        return False

    host, port = _target()
    if _port_open(host, port):
        logger.info("[mediamtx] %s:%d 已有服务在监听, 跳过自启动", host, port)
        return True

    exe = _resolve_exe()
    if not exe:
        logger.error("[mediamtx] 找不到 mediamtx.exe: 请设置 VP_MEDIAMTX_BIN 指向可执行文件"
                     "（当前值=%r）; 本地 HLS 将不可用", os.getenv('VP_MEDIAMTX_BIN', ''))
        return False

    with _LOCK:
        if _PROC is not None and _PROC.poll() is None:
            return True

        # 用 mediamtx.exe 所在目录做 cwd, 保证它读到同目录的 mediamtx.yml
        workdir = os.path.dirname(os.path.abspath(exe))
        log_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__)))), 'logs', 'mediamtx.log')
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            _LOGF = open(log_path, 'ab', buffering=0)
        except OSError as e:
            logger.warning("[mediamtx] 日志文件不可写(%s), 仅丢弃输出", e)
            _LOGF = None

        creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0) if os.name == 'nt' else 0
        try:
            _PROC = subprocess.Popen(
                [exe],
                cwd=workdir,
                stdin=subprocess.DEVNULL,
                stdout=_LOGF or subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
            )
        except OSError as e:
            logger.error("[mediamtx] 启动失败: %s", e)
            _PROC = None
            return False

        try:
            timeout = float(os.getenv('VP_MEDIAMTX_START_TIMEOUT', 10))
        except (TypeError, ValueError):
            timeout = 10.0
        deadline = time.time() + timeout
        while time.time() < deadline:
            if _PROC.poll() is not None:
                logger.error("[mediamtx] 进程已退出, exitcode=%s, 详见 logs/mediamtx.log",
                             _PROC.returncode)
                _PROC = None
                return False
            if _port_open(host, port):
                logger.info("[mediamtx] 已启动, pid=%s, RTSP %s:%d（HLS 端口见 mediamtx.yml）",
                            _PROC.pid, host, port)
                return True
            time.sleep(0.2)

        logger.error("[mediamtx] %.0fs 内未监听 %s:%d, 详见 logs/mediamtx.log", timeout, host, port)
        return False


def shutdown():
    """只回收自己拉起来的进程；外部手动启动的不动。"""
    global _PROC, _LOGF
    with _LOCK:
        proc, _PROC = _PROC, None
        logf, _LOGF = _LOGF, None
    if proc is not None and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        logger.info("[mediamtx] 已停止")
    if logf is not None:
        try:
            logf.close()
        except OSError:
            pass


atexit.register(shutdown)
