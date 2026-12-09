"""
数据库业务操作(写入/更新)集中在这里。
调用方(snapshot.py、analyzer.py)只传业务参数,不碰 SQLAlchemy 细节。
"""

from sqlalchemy import func, select

from backend.adapters.logging import setup_logger
from backend.db.database import SessionLocal
from backend.db.models import Event

logger = setup_logger()


def update_event_analysis(session_id: str,
                          event_folder: str,
                          **fields) -> bool:
    """
    把 VLM 分析结果回填到对应的事件行(UPDATE)。

    定位: 完整的事件目录对应的首张截图路径，兼容 Windows 和 Linux 的路径分隔符。
    fields: 只更新传入的键(如 is_real / severity / analyze_result),
            值为 None 也照写(表示"分析后确认无此项")。

    返回: True=更新到行; False=没找到对应事件(不报错,只记日志)。
    """
    image_path = f'snapshots/{session_id}/{event_folder}/1.jpg'
    q = select(Event).where(
        Event.session_id == session_id,
        func.replace(Event.image_path, '\\', '/') == image_path,
    ).order_by(Event.id.desc()).limit(1)

    db = SessionLocal()
    try:
        event = db.scalars(q).first()
        if event is None:
            logger.warning("[DB] 回填未找到事件 client=%s folder=%s", session_id, event_folder)
            return False
        for key, value in fields.items():
            if hasattr(event, key):
                setattr(event, key, value)
            else:
                logger.warning("[DB] Event 无字段 %s,跳过", key)
        db.commit()
        logger.info("[DB] VLM回填完成 client=%s folder=%s is_real=%s sev=%s",
                    session_id, event_folder,
                    fields.get('is_real'), fields.get('severity'))
        return True
    except Exception as ex:
        db.rollback()
        logger.error("[DB] VLM回填失败 client=%s folder=%s: %s", session_id, event_folder, ex)
        return False
    finally:
        db.close()


def pending_event_folders(session_id: str) -> set[str]:
    """返回该连接已入库、尚未写入分析结果的事件目录名。"""
    query = select(Event.image_path).where(
        Event.session_id == session_id,
        (Event.analyze_result.is_(None) | (Event.analyze_result == '')),
    )
    prefix = f'snapshots/{session_id}/'
    folders = set()
    with SessionLocal() as db:
        for path in db.scalars(query):
            normalized_path = (path or '').replace('\\', '/')
            if normalized_path.startswith(prefix) and normalized_path.endswith('/1.jpg'):
                folders.add(normalized_path[len(prefix):-len('/1.jpg')])
    return folders
