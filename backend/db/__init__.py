"""
backend.db - 数据库模块（原 vp.db，已归后端）

对外暴露：
- Base / engine / SessionLocal / init_db：连接与建表
- Event / VideoRun / Config / User：四张表模型
"""

from backend.db.database import Base, engine, init_db, SessionLocal
from backend.db.models import Config, Event, QAHistory, User, VideoRun

__all__ = [
    'Base', 'engine', 'SessionLocal', 'init_db',
    'Event', 'VideoRun', 'Config', 'User', 'QAHistory',
]
