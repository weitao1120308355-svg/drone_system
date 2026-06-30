"""
vp.web - Flask Web 服务模块
"""

from vp.web.app_factory import create_app
from vp.web import routes

__all__ = ['create_app', 'routes']
