"""巡检任务目录及任务对应的数据库事件范围。"""

from collections import defaultdict
from datetime import datetime
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert

from backend.db.database import SessionLocal
from backend.db.models import Event, InspectionRun


INSPECTION_START_FILE = '.started_at'


def _insert_start(db, session_id, started_at, task_name=None):
    statement = insert(InspectionRun).values(
        session_id=session_id, started_at=started_at, task_name=task_name,
    ).on_conflict_do_nothing(index_elements=['session_id', 'started_at'])
    db.execute(statement)


def record_inspection_start(session_id, started_at, task_name=None):
    with SessionLocal.begin() as db:
        _insert_start(db, session_id, started_at, task_name)


def import_saved_inspection_starts():
    """保留旧版本为各连接落盘的最近一次巡检边界。"""
    with SessionLocal.begin() as db:
        for marker in Path('snapshots').glob(f'*/{INSPECTION_START_FILE}'):
            try:
                started_at = datetime.strptime(marker.read_text(encoding='ascii').strip(), '%Y-%m-%d_%H-%M-%S-%f')
            except (OSError, ValueError):
                continue
            _insert_start(db, marker.parent.name, started_at)


def inspection_ranges(db):
    """列出任务和事件时间区间，旧事件以能确认的连接及边界归组。"""
    runs_by_session = defaultdict(list)
    for run in db.scalars(select(InspectionRun).order_by(InspectionRun.started_at, InspectionRun.id)):
        runs_by_session[run.session_id].append(run)

    first_events = dict(db.execute(select(Event.session_id, func.min(Event.timestamp)).group_by(Event.session_id)).all())
    inspections = []
    for session_id in runs_by_session.keys() | first_events.keys():
        runs = runs_by_session.get(session_id, [])
        first_start = runs[0].started_at if runs else None
        first_event = first_events.get(session_id)
        if first_event is not None and (first_start is None or first_event < first_start):
            inspections.append(dict(
                id=f'legacy-{session_id}', session_id=session_id, started_at=first_event,
                task_name=None, lower_bound=None, upper_bound=first_start,
            ))

        for index, run in enumerate(runs):
            next_start = runs[index + 1].started_at if index + 1 < len(runs) else None
            inspections.append(dict(
                id=f'run-{run.id}', session_id=session_id, started_at=run.started_at,
                task_name=run.task_name, lower_bound=run.started_at, upper_bound=next_start,
            ))

    return sorted(inspections, key=lambda task: (task['started_at'], task['id']), reverse=True)


def inspection_events(db, inspection):
    """按连接和左闭右开的时间区间查询，避免同一事件进入两次巡检。"""
    query = select(Event).where(Event.session_id == inspection['session_id'])
    if inspection['lower_bound'] is not None:
        query = query.where(Event.timestamp >= inspection['lower_bound'])
    if inspection['upper_bound'] is not None:
        query = query.where(Event.timestamp < inspection['upper_bound'])
    return db.scalars(query.order_by(Event.timestamp.desc(), Event.id.desc()))
