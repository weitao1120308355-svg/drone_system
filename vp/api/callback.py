"""
状态回调投递（6.10）。

独立后台线程 + 有界队列：回调失败绝不能拖慢调度线程或影响任务本身。
重试策略：首次失败后间隔 1s / 5s / 15s 各重试一次，仍失败则记录 WARN 放弃。
"""

import queue
import threading
import time

import httpx

from vp.api.registry import now_iso
from vp.logging_config import setup_logger

logger = setup_logger()

RETRY_DELAYS = (1.0, 5.0, 15.0)


class CallbackDispatcher:
    def __init__(self, timeout_s=5.0):
        self.timeout_s = float(timeout_s)
        self._q = queue.Queue(maxsize=2000)
        self._running = False
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        self._running = True
        self._thread = threading.Thread(target=self._worker, daemon=True, name="algo-callback")
        self._thread.start()

    def stop(self, timeout=3.0):
        self._running = False
        # 排队中的回调放完（最多等 timeout 秒）
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def send(self, url, msg_type, job_id, data):
        """投递一条回调。队列满时丢弃并告警（不阻塞调用方）。"""
        if not url:
            return
        payload = {'type': msg_type, 'job_id': job_id, 'ts': now_iso(), 'data': data}
        try:
            self._q.put_nowait((url, payload))
        except queue.Full:
            logger.warning("回调队列已满, 丢弃回调: job_id=%s type=%s", job_id, msg_type)

    # ------------------------------------------------------------------
    def _worker(self):
        while self._running or not self._q.empty():
            try:
                url, payload = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self._deliver(url, payload)
            except Exception as e:
                logger.warning("回调投递异常: %s", e)

    def _deliver(self, url, payload):
        job_id = payload.get('job_id')
        delay = 0.0
        for attempt in range(len(RETRY_DELAYS) + 1):
            if delay:
                time.sleep(delay)
            try:
                resp = httpx.post(url, json=payload, timeout=self.timeout_s)
                if 200 <= resp.status_code < 300:
                    logger.debug("回调成功: job_id=%s type=%s", job_id, payload.get('type'))
                    return True
                logger.warning("回调返回 %s: job_id=%s url=%s", resp.status_code, job_id, url)
            except Exception as e:
                logger.warning("回调失败(第 %d 次): job_id=%s url=%s err=%s",
                               attempt + 1, job_id, url, e)
            if attempt < len(RETRY_DELAYS):
                delay = RETRY_DELAYS[attempt]
        logger.warning("回调放弃: job_id=%s type=%s url=%s", job_id, payload.get('type'), url)
        return False
