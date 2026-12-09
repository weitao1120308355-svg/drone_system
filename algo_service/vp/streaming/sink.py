"""
流水线输出通道（sink）。

流水线（VisionModel / AsyncStreamEncoder）只依赖本模块定义的接口，
不再直接调用 socketio.emit。旧单体注入 LegacySocketSink（保持旧行为），
算法服务注入 WorkerQueueSink（把消息放进 mp.Queue）。

接口三条：
  on_frame(job_id, message, legacy_payload=None)  输出一帧检测结果
  on_reset(job_id, message)                       输出流会话重置
  on_state(job_id, state, detail)                 输出任务状态变化

`legacy_payload` 只有 wants_legacy_payload=True 的 sink（旧单体）需要：
里面是旧的 new_frame 结构（含 JPEG 字节、items_info），旧前端依赖它。
"""


class FrameSink:
    """输出接口。实现方决定消息去哪。"""

    # 是否需要旧格式载荷（含 JPEG）。旧单体 True，算法服务 False。
    wants_legacy_payload = False
    # 发送 stream_prepared 前是否要等 HLS 可读（旧单体需要，算法服务不关心 HLS）。
    wants_hls_wait = False

    def on_frame(self, job_id, message, legacy_payload=None):
        raise NotImplementedError

    def on_reset(self, job_id, message):
        raise NotImplementedError

    def on_state(self, job_id, state, detail):
        raise NotImplementedError


class LegacySocketSink(FrameSink):
    """旧单体：把消息按改造前的格式通过 Socket.IO 发出去。

    socketio_like 只需要有 emit(event, data, room=...) 一个方法，
    所以既可以是 flask_socketio 的 SocketIO，也可以是 worker 进程里的 RemoteSocketIO。
    """

    wants_legacy_payload = True
    wants_hls_wait = True

    def __init__(self, socketio_like):
        # 支持传实例或 provider（延迟取，避免初始化时 socketio 还是 None）
        self._provider = socketio_like if callable(socketio_like) else (lambda: socketio_like)

    def _emit(self, event, data, room=None):
        socketio = self._provider()
        if socketio is None:
            return False
        try:
            socketio.emit(event, data, room=room)
            return True
        except Exception:
            return False

    def on_frame(self, job_id, message, legacy_payload=None):
        if legacy_payload is None:
            return
        self._emit('new_frame', legacy_payload, room=job_id)

    def on_reset(self, job_id, message):
        # 旧前端没有 reset 概念，靠 new_frame 里的 stream_generation 自行区分会话
        return

    def on_state(self, job_id, state, detail):
        detail = detail or {}
        event = detail.get('legacy_event')
        payload = detail.get('legacy_payload')
        if event:
            self._emit(event, payload, room=job_id)
