"""事件落盘与入库。

目录结构与文件（文档 8.5）：
    snapshots/{client_id}/
    ├── .started_at                                  起流时写
    └── itemsID_{id}-{时间}-{class}/
        ├── 1.jpg ~ 4.jpg
        ├── itemsID_{id}-{时间}-{class}.txt
        └── analyze_results.md                       VLM 回填后写

数据库定位靠 image_path（正斜杠、固定 snapshots/ 前缀），
回填时复用 vp/db/repo.py 的 update_event_analysis()，那边是按这个字符串找行的。
"""

import os
import threading
from collections import OrderedDict

import cv2

from backend.adapters import database as dbapi
from backend.adapters.logging import setup_logger

logger = setup_logger(__name__)

# 数据库里的路径前缀固定写 snapshots/：vp/db/repo.py 与 vp/db/inspections.py
# 都按这五个字符找文件和行，跟着 BE_SNAPSHOT_DIR 改会让回填失效。
DB_PATH_PREFIX = 'snapshots'


class LineCache:
    """按 frame_id 缓存"每帧所有目标拼成的一行"，供截图写 txt 时取用。

    文档 8.2 表 B：后端拿不到画在画面上的标牌文字，统一用固定格式拼一行。
    """

    def __init__(self, maxlen=600):
        self._data = OrderedDict()
        self._maxlen = int(maxlen)
        self._lock = threading.Lock()

    def put(self, frame_id, line):
        with self._lock:
            self._data[frame_id] = line
            while len(self._data) > self._maxlen:
                self._data.popitem(last=False)

    def get(self, frame_id, default=''):
        with self._lock:
            return self._data.get(frame_id, default)


def build_txt_line(items_info):
    """表 B：一帧内所有目标拼成一行，格式与旧版一致。"""
    parts = []
    for item in items_info or []:
        try:
            conf = float(item.get('conf') or 0)
        except (TypeError, ValueError):
            conf = 0.0
        xy = item.get('p_location_xy') or ['0', '0']
        parts.append(
            '%s id=%s conf=%.2f pixel_location_XY:[%s, %s] pixel_Width:%s pixel_Height:%s |'
            % (item.get('class_name'), item.get('id'), conf, xy[0], xy[1],
               item.get('p_w'), item.get('p_h')))
    return ' '.join(parts)


class EventStore:

    def __init__(self, settings, socketio, client_id):
        self._settings = settings
        self._socketio = socketio
        self.client_id = client_id
        self._session_dir = settings.snapshot_path(client_id)
        # (session_id, event_name) -> 触发帧号，只用于 /v1/analyze 的 context
        self._frame_ids = OrderedDict()
        self._lock = threading.Lock()

    def frame_id_of(self, session_id, event_name):
        with self._lock:
            return self._frame_ids.get((session_id, event_name))

    def save(self, hit, captured, line_for_frame):
        """落盘 + 入库。captured 是 [(frame_id, ndarray)]，可为 0～4 张。

        返回 True 表示入库成功。
        """
        if not captured:
            logger.warning('[event:%s] 没有取到任何截图，丢弃事件 %s',
                           self.client_id, hit.event_name)
            return False

        event_dir = os.path.join(self._session_dir, hit.event_name)
        try:
            os.makedirs(event_dir, exist_ok=True)
        except OSError as exc:
            logger.error('[event:%s] 建目录失败 %s: %s', self.client_id, event_dir, exc)
            return False

        saved_ids = []
        txt_lines = []
        for index, (frame_id, frame) in enumerate(sorted(captured, key=lambda x: x[0]), start=1):
            if frame is None:
                continue
            path = os.path.join(event_dir, '%d.jpg' % index)
            try:
                resized = self._half(frame)
                if not cv2.imwrite(path, resized):
                    logger.warning('[event:%s] 截图写入失败: %s', self.client_id, path)
                    continue
            except Exception as exc:
                logger.warning('[event:%s] 截图处理失败 %s: %s', self.client_id, path, exc)
                continue
            saved_ids.append(frame_id)
            txt_lines.append(line_for_frame(frame_id))

        if not saved_ids:
            logger.error('[event:%s] 4 张截图全部写入失败，丢弃事件 %s',
                         self.client_id, hit.event_name)
            return False

        logger.info('[event:%s] 截图完成 %s 帧号=%s', self.client_id, hit.event_name, saved_ids)
        self._write_txt(event_dir, hit.event_name, txt_lines)
        return self._insert(hit)

    # ------------------------------------------------------------------ 内部
    @staticmethod
    def _half(frame):
        """缩到原尺寸 50%，与旧版一致（cv2.INTER_AREA）。"""
        height, width = frame.shape[:2]
        return cv2.resize(frame, (max(1, width // 2), max(1, height // 2)),
                          interpolation=cv2.INTER_AREA)

    def _write_txt(self, event_dir, event_name, lines):
        txt_path = os.path.join(event_dir, '%s.txt' % event_name)
        try:
            with open(txt_path, 'w', encoding='utf-8') as handle:
                for line in lines:
                    handle.write((line or '') + '\n')
        except OSError as exc:
            logger.error('[event:%s] 写 txt 失败 %s: %s', self.client_id, txt_path, exc)

    def _attributes(self, hit, item_info):
        attrs = {}
        if item_info.get('velocity') is not None:
            try:
                attrs['velocity'] = round(float(item_info['velocity']), 2)
            except (TypeError, ValueError):
                pass
        if item_info.get('Pose') is not None:
            attrs['pose'] = item_info['Pose']
        if item_info.get('plate') is not None:
            attrs['plate'] = item_info['plate']
        if item_info.get('p_w') is not None:
            attrs['box_w'] = item_info['p_w']
        if item_info.get('p_h') is not None:
            attrs['box_h'] = item_info['p_h']
        if hit.event_type:
            attrs['event_type'] = hit.event_type
        return attrs

    def _insert(self, hit):
        Event = dbapi.event_model()

        item_info = hit.item_info
        try:
            det_conf = float(item_info.get('conf', 0) or 0)
        except (TypeError, ValueError):
            det_conf = None

        geo = item_info.get('geo') or {}
        image_path = '%s/%s/%s/1.jpg' % (DB_PATH_PREFIX, self.client_id, hit.event_name)
        row = Event(
            session_id=self.client_id,
            trigger_id=str(hit.item_id),
            timestamp=hit.triggered_at,
            category=hit.class_name,
            det_confidence=det_conf,
            image_path=image_path,
            attributes=self._attributes(hit, item_info),
            lat=geo.get('lat'),
            lon=geo.get('lon'),
            alt_m=geo.get('alt_m'),
            h_acc_m=geo.get('h_acc_m'),
            v_acc_m=geo.get('v_acc_m'),
        )

        db = dbapi.session()
        try:
            db.add(row)
            db.commit()
            logger.info('[DB] 事件已入库 id=%s cat=%s session=%s attrs=%s',
                        row.id, hit.class_name, self.client_id, row.attributes)
            if row.lat is not None and row.lon is not None:
                logger.info('[DB] geo id=%s lat=%.6f lon=%.6f', row.id, row.lat, row.lon)
            else:
                logger.info('[DB] geo id=%s geo=none（遥测缺 lat/lon 或该框未映射到地面）', row.id)
        except Exception as exc:
            db.rollback()
            logger.error('[DB] 事件入库失败 %s: %s', hit.event_name, exc)
            return False
        finally:
            db.close()

        with self._lock:
            self._frame_ids[(self.client_id, hit.event_name)] = hit.frame_id
            while len(self._frame_ids) > 2000:
                self._frame_ids.popitem(last=False)

        self._emit_event_created(hit)
        return True

    def _emit_event_created(self, hit):
        if self._socketio is None:
            return
        try:
            self._socketio.emit('event_created', {
                'client_id': self.client_id,
                'category': hit.class_name,
                'folder': hit.event_name,
            }, room=self.client_id)
        except Exception as exc:
            logger.debug('[emit] event_created 推送失败: %s', exc)
