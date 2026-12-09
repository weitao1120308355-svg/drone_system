"""
数据库初始化 - 连接 SQLite 并建表

设计要点：
- SQLite 单文件数据库，零安装，路径由 VP_DB_PATH 环境变量控制
- 本项目是多线程的，因此连接时设 check_same_thread=False，
  但真正读写时仍遵循「每次开 session、用完即关」的约定，不长期共享连接
"""

import os

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from backend.adapters.logging import setup_logger
logger = setup_logger()


class Base(DeclarativeBase):
    """所有表模型的基类，建表时靠它收集表结构"""
    pass


def _db_url() -> str:
    """根据环境变量确定数据库文件位置（默认项目根目录 vp_data.db）"""
    db_path = os.getenv('VP_DB_PATH') or os.path.join(os.getcwd(), 'vp_data.db')
    db_path = os.path.abspath(db_path)

    # 确保存放目录存在
    db_dir = os.path.dirname(db_path)
    if db_dir and not os.path.exists(db_dir):
        os.makedirs(db_dir, exist_ok=True)

    return f"sqlite:///{db_path}"


# 全局引擎。check_same_thread=False 允许多线程使用（配合「用完即关 session」的约定）
engine = create_engine(_db_url(), connect_args={'check_same_thread': False, 'timeout': 30})  # timeout: SQLite 多进程写入的 busy 超时

# session 工厂：每次需要读写时从这里拿一个新 session
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    """建表（已存在的表不会改动）。服务启动时调用一次。"""
    # 延迟导入 models，确保所有模型都注册到 Base.metadata
    from backend.db import models  # noqa: F401
    from backend.db.inspections import import_saved_inspection_starts
    from backend.db.qa_sessions import migrate_qa_history

    Base.metadata.create_all(engine)
    migrate_qa_history(engine)
    import_saved_inspection_starts()
    logger.info("数据库初始化完成: %s", engine.url)
