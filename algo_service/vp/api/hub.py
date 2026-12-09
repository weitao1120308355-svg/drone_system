"""
FrameHub - API 进程内 job_id → WebSocket 连接的分发器。

线程模型：
  调度线程（WorkerPool._dispatcher）调用 publish()，只做非阻塞入队；
  事件循环里的发送协程调用 WSSubscriber.next() 真正写 socket。
  禁止在调度线程里直接 await 发送。

慢消费者：每个连接最多积压 WS_BUFFER_FRAMES 条，满了立即标记溢出，
由发送协程关闭连接（1013 slow consumer）。绝不静默丢单条消息。
"""

import asyncio
import threading


class SlowConsumer(Exception):
    """该连接积压超过上限，调用方应关闭连接。"""


_OVERFLOW = object()


class WSSubscriber:
    def __init__(self, loop, maxsize):
        self.loop = loop
        self.maxsize = max(1, int(maxsize))
        self.queue = asyncio.Queue()
        self.pending = 0
        self.closed = False
        self._lock = threading.Lock()

    def push(self, message):
        """线程安全入队。返回 False 表示连接已不可用。"""
        with self._lock:
            if self.closed:
                return False
            if self.pending >= self.maxsize:
                self.closed = True
                overflow = True
            else:
                self.pending += 1
                overflow = False
        if overflow:
            self.loop.call_soon_threadsafe(self.queue.put_nowait, _OVERFLOW)
            return False
        self.loop.call_soon_threadsafe(self.queue.put_nowait, message)
        return True

    async def next(self):
        item = await self.queue.get()
        if item is _OVERFLOW:
            raise SlowConsumer()
        self.pending = max(0, self.pending - 1)
        return item

    def close(self):
        with self._lock:
            self.closed = True


class FrameHub:
    def __init__(self, max_per_job=4, buffer_frames=512):
        self.max_per_job = max(1, int(max_per_job))
        self.buffer_frames = max(1, int(buffer_frames))
        self._lock = threading.Lock()
        self._subs = {}

    def subscribe(self, job_id, sub) -> bool:
        """注册连接；超过每任务并发上限返回 False。"""
        with self._lock:
            subs = self._subs.setdefault(job_id, set())
            if len(subs) >= self.max_per_job:
                return False
            subs.add(sub)
            return True

    def unsubscribe(self, job_id, sub):
        with self._lock:
            subs = self._subs.get(job_id)
            if not subs:
                return
            subs.discard(sub)
            if not subs:
                self._subs.pop(job_id, None)

    def publish(self, job_id, message):
        with self._lock:
            subs = list(self._subs.get(job_id, ()))
        for sub in subs:
            sub.push(message)

    def subscriber_count(self, job_id=None):
        with self._lock:
            if job_id is None:
                return sum(len(v) for v in self._subs.values())
            return len(self._subs.get(job_id, ()))
