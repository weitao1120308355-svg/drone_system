"""
vp.db - 数据库模块

对外暴露：
- Base / engine / SessionLocal / init_db：连接与建表
- Event / VideoRun / Config / User：四张表模型
"""

from vp.db.database import Base, engine, init_db, SessionLocal
from vp.db.models import Config, Event, QAHistory, User, VideoRun

__all__ = [
    'Base', 'engine', 'SessionLocal', 'init_db',
    'Event', 'VideoRun', 'Config', 'User', 'QAHistory',
]
