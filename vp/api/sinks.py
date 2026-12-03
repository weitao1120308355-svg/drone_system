"""
算法服务使用的 sink 实现（API 进程内联模式）。

池模式下 sink 在 worker 进程里（vp/runtime/worker.py 的 WorkerQueueSink），
消息经 mp.Queue 回到 API 进程；内联模式（VP_WORKER_PROCS=1）没有那个队列，
直接把流水线输出交给 API 进程的 handlers（任务表 + FrameHub + 回调）。
"""

from vp.streaming.sink import FrameSink


class HubSink(FrameSink):
    def __init__(self, handlers):
        # handlers 只需实现 on_frame / on_reset / on_state
        self.handlers = handlers

    def on_frame(self, job_id, message, legacy_payload=None):
        self.handlers.on_frame(job_id, message)

    def on_reset(self, job_id, message):
        self.handlers.on_reset(job_id, message)

    def on_state(self, job_id, state, detail):
        self.handlers.on_state(job_id, state, detail)
