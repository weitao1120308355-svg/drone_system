"""
6.6 逐帧结果：WS /v1/streams/{job_id}/frames

一条连接只对应一个任务；同一任务最多 WS_MAX_CONNECTIONS_PER_JOB 条。
发送协程在事件循环里写 socket，调度线程只往 WSSubscriber 的非阻塞队列投递。
"""

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from vp.api.hub import SlowConsumer, WSSubscriber
from vp.api.registry import now_iso
from vp.logging_config import setup_logger

logger = setup_logger()

router = APIRouter()

CLOSE_UNAUTHORIZED = 4401
CLOSE_NOT_FOUND = 4404
CLOSE_SLOW = 1013


def _state_message(job_id, data):
    return {'type': 'stream.state', 'job_id': job_id, 'ts': now_iso(), 'data': data}


async def _send_loop(websocket, sub):
    while True:
        message = await sub.next()
        try:
            await websocket.send_json(message)
        except (RuntimeError, WebSocketDisconnect):
            return


async def _recv_loop(websocket):
    # 客户端消息一律忽略；这里只用来感知断开
    try:
        while True:
            await websocket.receive()
    except (WebSocketDisconnect, RuntimeError):
        return


@router.websocket("/v1/streams/{job_id}/frames")
async def stream_frames(websocket: WebSocket, job_id: str):
    settings = websocket.app.state.settings
    svc = websocket.app.state.svc

    await websocket.accept()

    # 4.2：鉴权不通过就关闭（关闭码 4401）。必须先 accept 才能带业务关闭码，
    # 否则 starlette 只能回 HTTP 403，调用方拿不到 4401。
    if not settings.api_key or websocket.headers.get("x-api-key") != settings.api_key:
        await websocket.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
        return

    rec = svc.registry.get(job_id)
    if rec is None:
        await websocket.send_json(_state_message(job_id, {
            'state': 'failed', 'reason': 'job_not_found', 'last_frame_id': 0,
        }))
        await websocket.close(code=CLOSE_NOT_FOUND, reason="job not found")
        return

    sub = WSSubscriber(asyncio.get_running_loop(), settings.ws_buffer_frames)
    if not svc.hub.subscribe(job_id, sub):
        await websocket.close(code=CLOSE_SLOW, reason="too many connections")
        return

    try:
        # 先同步当前状态，调用方不必额外查一次 GET
        await websocket.send_json(_state_message(job_id, rec.state_payload()))

        if rec.is_terminal:
            # 终态任务：发一条状态就关
            await websocket.close()
            return

        logger.info("WS 已连接: job_id=%s (当前连接 %d)", job_id, svc.hub.subscriber_count(job_id))

        sender = asyncio.create_task(_send_loop(websocket, sub))
        receiver = asyncio.create_task(_recv_loop(websocket))
        done, pending = await asyncio.wait(
            {sender, receiver}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()

        exc = None
        for task in done:
            if not task.cancelled() and task.exception() is not None:
                exc = task.exception()
        if isinstance(exc, SlowConsumer):
            logger.warning("慢消费者, 关闭连接: job_id=%s", job_id)
            await websocket.close(code=CLOSE_SLOW, reason="slow consumer")
        elif exc is not None and not isinstance(exc, WebSocketDisconnect):
            logger.info("WS 发送结束: job_id=%s err=%s", job_id, exc)
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.warning("WS 异常: job_id=%s err=%s", job_id, e)
    finally:
        sub.close()
        svc.hub.unsubscribe(job_id, sub)
        logger.info("WS 已断开: job_id=%s", job_id)
