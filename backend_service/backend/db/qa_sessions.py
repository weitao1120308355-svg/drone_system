"""保存问答会话，读取会话概况和已完成的问答。"""

from datetime import datetime

from sqlalchemy import inspect, text
from sqlalchemy.orm import defer

from backend.db.database import SessionLocal
from backend.db.models import QAHistory, QASession


MAX_SESSION_TURNS = 20


def migrate_qa_history(engine) -> None:
    """补齐旧表字段，把缺少会话边界的历史保存在一个已结束的会话。"""
    with engine.begin() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        columns = {column['name'] for column in inspect(conn).get_columns('qa_history')}
        new_columns = {
            'session_id': 'INTEGER REFERENCES qa_sessions(id)',
            'turn_number': 'INTEGER',
            'verified_query': 'BOOLEAN NOT NULL DEFAULT 0',
            'source_turns': 'JSON',
            'result_rows': 'JSON',
        }
        for name, definition in new_columns.items():
            if name not in columns:
                conn.exec_driver_sql(f'ALTER TABLE qa_history ADD COLUMN {name} {definition}')

        legacy_turns = conn.execute(text(
            'SELECT id, created_at FROM qa_history WHERE session_id IS NULL ORDER BY created_at, id'
        )).all()
        if legacy_turns:
            archive = conn.execute(text(
                'INSERT INTO qa_sessions (created_at, ended_at) VALUES (:created_at, :ended_at)'
            ), {'created_at': legacy_turns[0].created_at, 'ended_at': legacy_turns[-1].created_at})
            conn.execute(text(
                'UPDATE qa_history SET session_id = :session_id, turn_number = :turn WHERE id = :id'
            ), [
                {'session_id': archive.lastrowid, 'turn': turn, 'id': row.id}
                for turn, row in enumerate(legacy_turns, start=1)
            ])
        conn.exec_driver_sql(
            'CREATE UNIQUE INDEX IF NOT EXISTS ix_qa_history_session_turn ON qa_history (session_id, turn_number)'
        )


def get_or_create_session() -> dict:
    """找到工作台的当前会话，返回只含问题的概况。"""
    with SessionLocal.begin() as db:
        session = _active_session(db)
        if session is None:
            session = QASession()
            db.add(session)
            db.flush()

        questions = db.query(QAHistory.turn_number, QAHistory.question).filter_by(session_id=session.id)
        questions = questions.order_by(QAHistory.turn_number).all()
        return {
            'id': session.id,
            'created_at': session.created_at.isoformat(sep=' ', timespec='seconds'),
            'turn_count': len(questions),
            'questions': [{'turn': number, 'question': question} for number, question in questions],
        }


def save_turn(session_id: int, turn: int, question: str, result: dict) -> dict:
    """保存最终问答，到达轮数上限时在同一个事务结束会话。"""
    with SessionLocal.begin() as db:
        session = db.get(QASession, session_id)
        if session is None or session.ended_at is not None:
            raise RuntimeError('当前会话已结束，请重新提问。')
        completed_at = datetime.now()
        record = QAHistory(
            session_id=session_id,
            turn_number=turn,
            created_at=completed_at,
            question=question,
            answer=result['answer'],
            mode=result['mode'],
            filters=result['filters'],
            total=result['total'],
            result_rows=result.get('rows', []) if result['mode'] in ('detail', 'aggregate') else None,
            verified_query=result['verified_query'],
            source_turns=result['source_turns'],
        )
        db.add(record)
        session_ended = turn >= MAX_SESSION_TURNS
        if session_ended:
            session.ended_at = completed_at
        return {'session_id': session_id, 'turn': turn, 'session_ended': session_ended, 'time': _turn_time(record)}


def read_turns(session_id: int, after_turn: int, through_turn: int) -> list:
    """按原始轮次顺序读取本次问题之前已经完成的连续问答。"""
    with SessionLocal() as db:
        rows = db.query(QAHistory).options(defer(QAHistory.result_rows)).filter(
            QAHistory.session_id == session_id,
            QAHistory.turn_number > after_turn,
            QAHistory.turn_number <= through_turn,
        ).order_by(QAHistory.turn_number).all()
        return [_turn_to_dict(row) for row in rows]


def active_history() -> dict:
    """返回网页要恢复的当前会话，按最新问答在前展示。"""
    with SessionLocal() as db:
        session = _active_session(db)
        if session is None:
            return {'session_id': None, 'history': []}
        rows = db.query(QAHistory).filter_by(session_id=session.id).order_by(QAHistory.turn_number.desc()).all()
        history = [{**_turn_to_dict(row), 'rows': row.result_rows} for row in rows]
        return {'session_id': session.id, 'history': history}


def close_session() -> bool:
    """结束当前会话，保留其中的问答。"""
    with SessionLocal.begin() as db:
        session = _active_session(db)
        if session is None:
            return False
        session.ended_at = datetime.now()
        return True


def _active_session(db):
    return db.query(QASession).filter(QASession.ended_at.is_(None)).order_by(QASession.id.desc()).first()


def _turn_time(row: QAHistory) -> str:
    return row.created_at.strftime('%Y年%m月%d日%H:%M:%S')


def _turn_to_dict(row: QAHistory) -> dict:
    return {
        'turn': row.turn_number,
        'time': _turn_time(row),
        'question': row.question,
        'answer': row.answer or '',
        'mode': row.mode,
        'filters': row.filters or {},
        'total': row.total,
        'verified_query': row.verified_query,
        'source_turns': row.source_turns or [],
    }
