"""算法服务客户端。

- client  AlgoClient：HTTP 控制面（起停流/遥测/分析）+ 帧 WebSocket 数据面

HTTP 请求走 httpx（每次独立连接），所有帧 WS 挂在一个后台 asyncio 循环上，
由 `algo-ws-loop` 线程托管。调用方（streaming.manager）只关心回调，不碰 asyncio。
"""

from backend.algo.client import AlgoClient, AlgoError

__all__ = ['AlgoClient', 'AlgoError']
