"""事件域：从帧判定出「该拍一张」，到图落地、入库、通知前端。

- judge  EventJudge + EventHit：四道闸（类别/置信度/越线/去重）
- store  EventStore：抓 4 张图、写 txt、插 Event 表、推 event_created
"""

from backend.events.judge import EventHit, EventJudge
from backend.events.store import EventStore, LineCache, build_txt_line

__all__ = ['EventHit', 'EventJudge', 'EventStore', 'LineCache', 'build_txt_line']
