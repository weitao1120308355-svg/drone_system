"""对外接口层：浏览器能看到的全部入口。

- routes       REST + Socket.IO，前端页面、/api/*、/snapshots、QA 都在这
- ws_shim      werkzeug 3.1 下 WebSocket 断连收尾的兼容垫片

本层只做「解析请求 → 调业务对象 → 拼响应」，不放业务规则。
routes 不在这里导出：它依赖 flask 与业务对象，由 app.py 按需导入。
"""

from backend.api.ws_shim import WerkzeugWebSocketShim

__all__ = ['WerkzeugWebSocketShim']
