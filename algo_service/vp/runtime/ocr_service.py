"""
ocr_service - 把 PaddleOCR 放到独立进程里跑

为什么必须分进程：
  1) paddle 初始化会把进程 OMP 线程数改成 1，连带压垮 cv2/torch 的并行度；
  2) paddle 单次识别在 CPU 上要几百毫秒，且会长时间占住 GIL，
     同步跑会把后处理线程拖死（实测单路 81fps -> 36fps，即使改成异步线程也救不回来，
     因为 GIL 是进程级的）。
放到独立进程后，视觉进程完全不 import paddle，OCR 慢只影响文字的刷新延迟，不影响出帧。

通信：视觉进程 submit(crop) -> OCR 进程识别 -> 回传文本列表；调用方永远读本地缓存。
"""

import multiprocessing as mp
import os
import queue
import threading
import time

from vp.logging_config import setup_logger
logger = setup_logger()


# ---------------------------------------------------------------- 子进程
def _ocr_child_main(in_q, out_q):
    """OCR 子进程主循环：只依赖 paddle，不 import torch/ultralytics。"""
    # 每个 OCR 子进程写自己的日志文件，避免多进程争抢同一文件导致轮转失败
    try:
        from vp.logging_config import configure_process_logging
        configure_process_logging('ocr%d' % os.getpid())
    except Exception:
        pass
    try:
        from paddleocr import PaddleOCR
    except Exception as e:  # 没装 paddle 也不影响主流程
        logger.error("[ocr-proc] 无法导入 paddleocr: %s", e)
        return

    # 子进程里线程数可以随便给，不会影响视觉进程
    os.environ.pop('OMP_NUM_THREADS', None)
    try:
        ocr = PaddleOCR(use_angle_cls=True, lang="ch", device='gpu')
    except Exception as e:
        logger.error("[ocr-proc] PaddleOCR 初始化失败: %s", e)
        return
    logger.info("[ocr-proc] PaddleOCR 就绪, pid=%s", os.getpid())

    while True:
        try:
            item = in_q.get(timeout=0.5)
        except queue.Empty:
            continue
        except (EOFError, OSError):
            break
        if item is None:
            break
        key, crop, cp_flag = item
        try:
            res = ocr(crop, cls=True)
            texts = res[1] if res and len(res) > 1 else []
        except Exception as e:
            logger.error("[ocr-proc] 识别失败: %s", e)
            texts = []
        try:
            out_q.put_nowait((key, texts))
        except Exception:
            pass

    logger.info("[ocr-proc] 退出")


# ---------------------------------------------------------------- 客户端（视觉进程内）
class OcrClient:
    """懒启动的 OCR 子进程客户端 + 结果缓存。"""

    def __init__(self, maxsize=64):
        self._ctx = mp.get_context('spawn')
        self._in = self._ctx.Queue(maxsize=maxsize)
        self._out = self._ctx.Queue()
        self._proc = None
        self._lock = threading.Lock()
        self._results = {}
        self._reader = None
        self._closed = False

    # ---- 生命周期
    def ensure_started(self):
        if self._proc is not None and self._proc.is_alive():
            return True
        if self._closed:
            return False
        try:
            self._proc = self._ctx.Process(
                target=_ocr_child_main, args=(self._in, self._out),
                name="vp-ocr", daemon=True,
            )
            self._proc.start()
            logger.info("[ocr] 子进程已启动, pid=%s", self._proc.pid)
            if self._reader is None:
                self._reader = threading.Thread(target=self._read_loop, daemon=True,
                                                name="ocr-reader")
                self._reader.start()
            return True
        except Exception as e:
            logger.error("[ocr] 子进程启动失败: %s", e)
            return False

    def _read_loop(self):
        while not self._closed:
            try:
                key, texts = self._out.get(timeout=0.5)
            except queue.Empty:
                continue
            except (EOFError, OSError):
                break
            except Exception as e:      # 反序列化等异常不能让读取线程退出
                logger.error("[ocr] 读取识别结果失败: %s", e)
                continue
            with self._lock:
                self._results[key] = texts

    def submit(self, key, crop, cp_flag):
        if not self.ensure_started():
            return False
        try:
            self._in.put_nowait((key, crop, cp_flag))
            return True
        except queue.Full:
            logger.debug("[ocr] 队列已满, 丢弃本次请求")
            return False

    def backlog(self):
        """待识别请求数，供调用方做背压（积压太多说明识别跟不上）。"""
        try:
            return self._in.qsize()
        except (NotImplementedError, OSError, AttributeError):
            return 0

    def take(self, key):
        with self._lock:
            return self._results.pop(key, None)

    def close(self):
        self._closed = True
        try:
            self._in.put_nowait(None)
        except Exception:
            pass
        if self._proc is not None:
            self._proc.join(timeout=2)
            if self._proc.is_alive():
                self._proc.terminate()


# ---------------------------------------------------------------- 全局单例
_CLIENT = None
_CLIENT_LOCK = threading.Lock()


def get_client() -> OcrClient:
    global _CLIENT
    if _CLIENT is not None:
        return _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is None:
            _CLIENT = OcrClient()
    return _CLIENT


def warmup():
    """提前把 OCR 子进程拉起来，避免第一次识别等模型加载。"""
    get_client().ensure_started()


def shutdown():
    global _CLIENT
    if _CLIENT is not None:
        _CLIENT.close()
        _CLIENT = None


import atexit  # noqa: E402

atexit.register(shutdown)
