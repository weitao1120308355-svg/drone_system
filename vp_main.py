"""
vp_main.py - 视觉处理服务入口
"""

import os

from vp.web import create_app

if __name__ == '__main__':
    app, socketio = create_app()
    host = os.getenv('VP_HOST', '0.0.0.0')
    port = int(os.getenv('VP_PORT', '80'))
    socketio.run(app, host=host, port=port, debug=False, allow_unsafe_werkzeug=True)
