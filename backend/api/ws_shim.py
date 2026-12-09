"""werkzeug 3.1 + engineio(threading) 的 websocket 收尾兼容垫片。

从 vp/web/app_factory.py 原样搬来（注释保留，改这个文件前先看这段说明）。

背景：engineio 的 SimpleWebSocketWSGI 直接把 environ['werkzeug.socket'] 交给
simple-websocket 收发，从不调用 WSGI 的 start_response。werkzeug 3.1 的
WSGIRequestHandler.execute() 在应用迭代结束后会执行 `if not headers_sent:
write(b"")`，而 write() 里 `assert status_set is not None` —— 于是**客户端一断开**
就抛 `AssertionError: write() before start_response`，并打印一大段
"Error on request"（连接期间数据其实完全正常，纯噪音 + 可能被客户端当成异常断开）。

做法：websocket 请求的 app 返回后（此时 websocket 已结束），如果应用始终没调用
start_response，就补一次 101，让 werkzeug 的收尾写入走正常路径；此时连接已断开，
写入失败会被 werkzeug 的 connection_dropped 分支静默处理，不会污染 websocket 数据。
"""


class WerkzeugWebSocketShim:

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        is_ws = (environ.get('HTTP_UPGRADE', '').lower() == 'websocket'
                 and 'werkzeug.socket' in environ)
        if not is_ws:
            return self.app(environ, start_response)

        called = []

        def _shim_start_response(status, headers, exc_info=None):
            called.append(True)
            return start_response(status, headers, exc_info)

        try:
            return self.app(environ, _shim_start_response)
        finally:
            if not called:
                try:
                    start_response('101 Switching Protocols', [
                        ('Upgrade', 'websocket'),
                        ('Connection', 'Upgrade'),
                    ])
                except Exception:
                    pass
