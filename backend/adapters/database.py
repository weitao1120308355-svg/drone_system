"""数据库适配：vp.db / vp.db.repo / vp.db.inspections 的唯一入口。

所有函数都在函数体内 import vp，原因：`vp/db/database.py` 在 import 时就按
`VP_DB_PATH` 建好 SQLAlchemy 引擎。如果在模块顶层导入，那么谁先 import
本模块，引擎就按谁当时的环境变量建好，之后再设 `VP_DB_PATH` 已经晚了。

调用方看到的只有这几个函数，不接触任何 ORM 细节以外的 vp 符号。
"""


# ---------------------------------------------------------------- 初始化
def init_db():
    """建表（已存在的表不受影响）。"""
    from vp.db import init_db as _init_db
    return _init_db()


# ---------------------------------------------------------------- 会话与模型
def session():
    """新建一个 Session。调用方负责 close，或用 with 语句。"""
    from vp.db import SessionLocal
    return SessionLocal()


def event_model():
    """Event ORM 类，用于查询和构造事件行。"""
    from vp.db import Event
    return Event


# ---------------------------------------------------------------- 事件读写
def pending_event_folders(client_id):
    """列出这个会话下还没分析的事件目录。"""
    from vp.db.repo import pending_event_folders as _func
    return _func(client_id)


def update_event_analysis(client_id, folder, **fields):
    """把分析结果回填到对应事件行。"""
    from vp.db.repo import update_event_analysis as _func
    return _func(client_id, folder, **fields)


# ---------------------------------------------------------------- 巡检任务
def record_inspection_start(*args, **kwargs):
    """记录一次巡检任务的开始（起流时调用）。"""
    from vp.db.inspections import record_inspection_start as _func
    return _func(*args, **kwargs)


def inspection_events(db, inspection):
    """取某次巡检任务覆盖的事件。"""
    from vp.db.inspections import inspection_events as _func
    return _func(db, inspection)


def inspection_ranges(db):
    """列出全部巡检任务及其时间范围。"""
    from vp.db.inspections import inspection_ranges as _func
    return _func(db)


def inspection_start_file():
    """巡检开始时间文件名（常量）。

    包成函数是为了不在 import 时就触发 vp.db 的引擎创建。
    """
    from vp.db.inspections import INSPECTION_START_FILE
    return INSPECTION_START_FILE
