"""
数据库业务操作(写入/更新)集中在这里。
调用方(snapshot.py、analyzer.py)只传业务参数,不碰 SQLAlchemy 细节。
"""

from typing import Optional

from sqlalchemy import select

from vp.logging_config import setup_logger
from vp.db.database import SessionLocal
from vp.db.models import Event

logger = setup_logger()


def update_event_analysis(session_id: str,
                          trigger_id: Optional[str],
                          category: Optional[str],
                          **fields) -> bool:
    """
    把 VLM 分析结果回填到对应的事件行(UPDATE)。

    定位: session_id + trigger_id + category,取最新一条(id 最大)。
    fields: 只更新传入的键(如 is_real / severity / suggestion / analyze_result),
            值为 None 也照写(表示"分析后确认无此项")。

    返回: True=更新到行; False=没找到对应事件(不报错,只记日志)。
    """
    q = select(Event).where(Event.session_id == session_id)
    if trigger_id is not None:
        q = q.where(Event.trigger_id == trigger_id)
    if category is not None:
        q = q.where(Event.category == category)
    q = q.order_by(Event.id.desc()).limit(1)

    db = SessionLocal()
    try:
        event = db.scalars(q).first()
        if event is None:
            logger.warning("[DB] 回填未找到事件 client=%s item=%s cat=%s",
                           session_id, trigger_id, category)
            return False
        for key, value in fields.items():
            if hasattr(event, key):
                setattr(event, key, value)
            else:
                logger.warning("[DB] Event 无字段 %s,跳过", key)
        db.commit()
        logger.info("[DB] VLM回填完成 client=%s item=%s cat=%s is_real=%s sev=%s",
                    session_id, trigger_id, category,
                    fields.get('is_real'), fields.get('severity'))
        return True
    except Exception as ex:
        db.rollback()
        logger.error("[DB] VLM回填失败 client=%s item=%s: %s",
                     session_id, trigger_id, ex)
        return False
    finally:
        db.close()
