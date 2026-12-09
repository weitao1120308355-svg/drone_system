"""
一次性迁移：给旧库的 events 表补经纬度 5 列（幂等，可重复执行）。
新库无需执行（create_all 直接建出完整表结构）。
运行：python -m backend.db.migrate_geo
"""

from sqlalchemy import inspect, text

from backend.db.database import engine

# SQLite 里 DOUBLE/FLOAT 都落成 8 字节 REAL，此处 DOUBLE 与 models.py 的 Double 类型保持一致
_NEW_COLS = [
    ("lat", "DOUBLE"),
    ("lon", "DOUBLE"),
    ("alt_m", "DOUBLE"),
    ("h_acc_m", "DOUBLE"),
    ("v_acc_m", "DOUBLE"),
]


def migrate_geo() -> None:
    insp = inspect(engine)
    existing = {c["name"] for c in insp.get_columns("events")}
    missing = [(name, typ) for name, typ in _NEW_COLS if name not in existing]
    if not missing:
        print("events 表已包含全部经纬度字段，无需迁移。")
        return
    with engine.begin() as conn:
        for name, typ in missing:
            conn.execute(text(f"ALTER TABLE events ADD COLUMN {name} {typ}"))
            print(f"  added column: {name} {typ}")
    print("迁移完成。")


if __name__ == "__main__":
    migrate_geo()
