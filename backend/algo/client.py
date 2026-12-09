"""算法服务客户端。

两件事：
1. HTTP 调用：起流 / 查流 / 停流 / 推遥测 / 调 VLM 分析（同步，供 Flask 处理线程用）。
2. 一个后台线程跑一个 asyncio 事件循环，所有任务的帧 WebSocket 都挂在这个循环上
   （文档 7.2：Flask-SocketIO 是 threading 模式，没有现成事件循环）。

回调约定（都在事件循环线程里被调用，必须马上返回，不能阻塞）：
    on_frame(job_id, message)         frame 消息
    on_reset(job_id, message)         reset 消息
    on_state(job_id, state, data)     stream.state 消息
    is_active(job_id) -> bool         任务在后端是否仍活动（决定断线要不要重连）
"""

import asyncio
import json
import threading

import httpx

from backend.adapters.logging import setup_logger

logger = setup_logger(__name__)

CLOSE_UNAUTHORIZED = 4401
CLOSE_NOT_FOUND = 4404
CLOSE_SLOW_CONSUMER = 1013


class AlgoError(Exception):
    """算法服务返回非 2xx，或根本连不上。"""

    def __init__(self, status, code, message):
        super().__init__('%s %s' % (status, message))
        self.status = status
        self.code = code or ''
        self.message = message or ''

    @property
    def unreachable(self):
        return self.status == 0


class AlgoClient:

    def __init__(self, settings):
        self._settings = settings
        self._base = settings.algo_url
        self._key = settings.algo_api_key
        self._http = httpx.Client(
            base_url=self._base,
            headers={'X-API-Key': self._key},
            timeout=settings.http_timeout_s,
        )

        self._loop = None
        self._thread = None
        self._tasks = {}
        self._tasks_lock = threading.Lock()
        self._closing = threading.Event()
        self._shutdown_done = False

        # 由 app.py 在 JobManager 建好后 bind()
        self._on_frame = None
        self._on_reset = None
        self._on_state = None
        self._is_active = lambda job_id: False

    # ------------------------------------------------------------------ 生命周期
    def bind(self, on_frame, on_reset, on_state, is_active):
        self._on_frame = on_frame
        self._on_reset = on_reset
        self._on_state = on_state
        self._is_active = is_active

    def start(self):
        if self._thread is not None:
            return
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run_loop, name='algo-ws-loop', daemon=True)
        self._thread.start()
        logger.info('算法客户端事件循环已启动 (algo=%s)', self._base)

    def _run_loop(self):
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_forever()
        finally:
            try:
                self._loop.close()
            except Exception:
                pass

    def shutdown(self):
        """进程退出：撤销所有 WS 任务并关掉事件循环（可重复调用）。"""
        with self._tasks_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
            job_ids = list(self._tasks)
        self._closing.set()
        for job_id in job_ids:
            self.unsubscribe(job_id)
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread is not None:
            self._thread.join(timeout=3)
        try:
            self._http.close()
        except Exception:
            pass
        logger.info('算法客户端已关闭')

    # ------------------------------------------------------------------ HTTP
    def _request(self, method, path, json_body=None, timeout=None):
        kwargs = {'timeout': timeout} if timeout else {}
        try:
            resp = self._http.request(method, path, json=json_body, **kwargs)
        except httpx.HTTPError as exc:
            raise AlgoError(0, 'UNREACHABLE', '算法服务不可用: %s' % exc)

        body = None
        if resp.content:
            try:
                body = resp.json()
            except ValueError:
                body = None
        if resp.status_code >= 400:
            code = (body or {}).get('code') if isinstance(body, dict) else ''
            message = (body or {}).get('message') if isinstance(body, dict) else ''
            raise AlgoError(resp.status_code, code, message or resp.text)
        return resp.status_code, body

    def create_stream(self, payload):
        """POST /v1/streams。成功返回 body（202）。"""
        status, body = self._request('POST', '/v1/streams', payload)
        logger.info('起流 job_id=%s stream_key=%s 状态码=%s state=%s',
                    payload.get('job_id'), payload.get('stream_key'),
                    status, (body or {}).get('state'))
        return body or {}

    def get_stream(self, job_id):
        """GET /v1/streams/{job_id}；404 返回 None（任务已过保留期）。"""
        try:
            _, body = self._request('GET', '/v1/streams/%s' % job_id)
            return body or {}
        except AlgoError as exc:
            if exc.status == 404:
                return None
            raise

    def delete_stream(self, job_id):
        """DELETE /v1/streams/{job_id}；返回 (状态码, body)。404/202 都要由调用方分别处理。"""
        try:
            return self._request('DELETE', '/v1/streams/%s' % job_id)
        except AlgoError as exc:
            if exc.status in (404, 202):
                return exc.status, None
            raise

    def push_telemetry(self, job_id, payload):
        """POST /v1/streams/{job_id}/telemetry。404 = 任务已结束，忽略。"""
        try:
            self._request('POST', '/v1/streams/%s/telemetry' % job_id, payload)
        except AlgoError as exc:
            if exc.status == 404:
                logger.debug('遥测忽略：任务已结束 job_id=%s', job_id)
                return False
            raise
        return True

    def analyze(self, payload):
        """POST /v1/analyze；返回 (状态码, body)。超时报 504 由调用方决定是否重试。"""
        try:
            return self._request('POST', '/v1/analyze', payload,
                                 timeout=self._settings.analyze_timeout_s)
        except AlgoError as exc:
            if exc.unreachable:
                # 连不上等同于超时，交给调用方按 504 处理
                raise AlgoError(504, 'UNREACHABLE', exc.message)
            raise

    def health(self):
        _, body = self._request('GET', '/v1/health')
        return body or {}

    # ------------------------------------------------------------------ WS
    def subscribe(self, job_id):
        """为一个任务挂上帧 WebSocket（幂等）。"""
        if self._loop is None:
            logger.error('算法客户端还没启动，无法订阅 job_id=%s', job_id)
            return
        with self._tasks_lock:
            if job_id in self._tasks:
                return
            future = asyncio.run_coroutine_threadsafe(self._consume(job_id), self._loop)
            self._tasks[job_id] = future
        logger.info('已订阅帧消息 job_id=%s', job_id)

    def unsubscribe(self, job_id):
        with self._tasks_lock:
            future = self._tasks.pop(job_id, None)
        if future is not None:
            future.cancel()
            logger.info('已取消帧订阅 job_id=%s', job_id)

    async def _consume(self, job_id):
        """单任务的帧消费协程：断线重连、终态收尾。"""
        url = self._settings.ws_url_for(job_id)
        attempt = 0
        while not self._closing.is_set() and self._is_active(job_id):
            close_code = None
            try:
                await self._read_until_closed(url, job_id)
            except _Terminal as stop:
                logger.info('WS 结束 job_id=%s: %s', job_id, stop.reason)
                self._emit_state(job_id, 'failed', {'reason': stop.reason})
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:                    # 连接失败 / 被重置 / 慢消费者被踢
                close_code = getattr(exc, 'code', None)
                logger.warning('WS 断开 job_id=%s code=%s err=%s', job_id, close_code, exc)

            if self._closing.is_set() or not self._is_active(job_id):
                return

            attempt += 1
            if attempt > self._settings.ws_reconnect_max:
                logger.error('WS 重连 %d 次仍失败，核对任务状态 job_id=%s',
                             self._settings.ws_reconnect_max, job_id)
                await self._reconcile(job_id)
                return
            await asyncio.sleep(1.0)

    async def _read_until_closed(self, url, job_id):
        import websockets
        from websockets.exceptions import ConnectionClosed

        connect_kwargs = {
            'additional_headers': {'X-API-Key': self._key},
            'max_queue': None,
            'open_timeout': 10,
            'ping_interval': 20,
            'close_timeout': 2,
        }
        try:
            connector = websockets.connect(url, **connect_kwargs)
        except TypeError:
            # websockets < 14 用 extra_headers / 老参数名
            connect_kwargs.pop('additional_headers', None)
            connect_kwargs['extra_headers'] = {'X-API-Key': self._key}
            connector = websockets.connect(url, **connect_kwargs)

        try:
            async with connector as ws:
                async for raw in ws:    #类似一个针对迭代器的while True循环 一直在这里取消息
                    self._dispatch(job_id, raw)
        except ConnectionClosed as exc:
            code = exc.code
            if code == CLOSE_NOT_FOUND:
                raise _Terminal('job_not_found')
            if code == CLOSE_UNAUTHORIZED:
                logger.error('算法服务拒绝 WS 鉴权：BE_ALGO_API_KEY 与 ALGO_API_KEY 不一致')
                raise _Terminal('unauthorized')
            if code == CLOSE_SLOW_CONSUMER:
                logger.warning('算法服务判定为慢消费者，准备重连 job_id=%s', job_id)
            raise

    def _dispatch(self, job_id, raw):
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning('WS 收到非 JSON 消息 job_id=%s', job_id)
            return

        kind = message.get('type')
        if kind == 'frame':
            if self._on_frame is not None:
                self._on_frame(job_id, message)
        elif kind == 'reset':
            logger.warning('流会话重置 job_id=%s generation=%s reason=%s',
                           job_id, message.get('generation'), message.get('reason'))
            if self._on_reset is not None:
                self._on_reset(job_id, message)
        elif kind == 'stream.state':
            data = message.get('data') or {}
            self._emit_state(job_id, data.get('state'), data)
        else:
            logger.debug('忽略未知 WS 消息类型 job_id=%s type=%s', job_id, kind)

    def _emit_state(self, job_id, state, data):
        if not state or self._on_state is None:
            return
        try:
            self._on_state(job_id, state, data or {})
        except Exception as exc:
            logger.error('处理状态回调失败 job_id=%s state=%s: %s', job_id, state, exc)

    async def _reconcile(self, job_id):
        """WS 连续失败后查一次任务状态；查不到就按终态处理。"""
        try:
            detail = await asyncio.to_thread(self.get_stream, job_id)
        except AlgoError as exc:
            logger.error('核对任务状态失败 job_id=%s: %s', job_id, exc.message)
            return
        if detail is None:
            self._emit_state(job_id, 'failed', {'reason': 'job_not_found'})
            return
        self._emit_state(job_id, detail.get('state'), detail)


class _Terminal(Exception):
    """WS 侧已经能确定任务不会再有帧，直接按终态处理。"""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason
