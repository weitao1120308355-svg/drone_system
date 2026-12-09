"""事件判定：哪一帧的哪个目标触发了哪种事件。

从 vp/processors/snapshot.py 的 SnapshotReasoner 移植，**规则一条不改**（文档 8.4）。
区别只有两点：
1. 不再截图、不再入库（那些在 event_store.py）；
2. 输入是算法服务的 frame 消息，帧宽高来自抓图器（帧消息里没有尺寸）。
"""

import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime

from backend.adapters.logging import setup_logger

logger = setup_logger(__name__)


@dataclass
class EventHit:
    """一次触发。event_name 同时是截图目录名。"""
    event_name: str
    item_id: str
    class_name: str
    event_type: str
    frame_id: int
    triggered_at: datetime
    item_info: dict


class EventJudge:

    def __init__(self, client_id, video_width=1920, video_height=1080, enable=True):
        self.client_id = client_id
        # VP_LLM_ENABLE=false 时整个判定器不工作（文档 8.4 前提 / 14.4）
        self.enable = bool(enable)

        self.video_width = video_width
        self.video_height = video_height
        self.ratio = 0.1
        self._apply_size()

        # 支持触发的类别
        self.llm_infer_cls = {'car', 'person', 'cleaner', 'trash', 'truck',
                              'watering truck', 'Road cracks', 'Road signs'}
        self.event_conf_threshold = 0.4

        # 速度 / 尺寸触发阈值，None 表示不启用
        self.speed_threshold = None
        self.size_threshold = None

        # 违停检测
        self.illegal_parking_cls = {'car', 'truck', 'watering truck'}
        self.parking_window_secs = 5.0
        self.parking_speed_eps = 0.5
        self.parking_speed_field = 'velocity'
        self.parking_state = {}
        self.parking_state_max_age = 600

        self.reported_ids = {}
        self.id_stable_frames = 5
        self.id_frame_counts = {}
        self.reported_id_max_age = 300
        self.id_count_max_age = 600
        self.frame_counter = 0

        if not self.enable:
            logger.info('[judge:%s] VP_LLM_ENABLE=false，事件判定已禁用', client_id)

    # ------------------------------------------------------------------ 尺寸
    def _apply_size(self):
        self.w_range = [self.ratio * self.video_width, (1 - self.ratio) * self.video_width]
        self.h_range = [self.ratio * self.video_height, (1 - self.ratio) * self.video_height]

    def set_frame_size(self, width, height):
        if width and height and (width, height) != (self.video_width, self.video_height):
            self.video_width, self.video_height = int(width), int(height)
            self._apply_size()
            logger.info('[judge:%s] 判定区域按帧尺寸更新: %dx%d',
                        self.client_id, self.video_width, self.video_height)

    # ------------------------------------------------------------------ 状态
    def reset(self):
        """算法侧 ffmpeg 重启、帧号归零：清掉所有按帧号计数的状态（文档 7.2）。"""
        self.frame_counter = 0
        self.reported_ids.clear()
        self.id_frame_counts.clear()
        self.parking_state.clear()
        logger.warning('[judge:%s] 事件判定状态已重置', self.client_id)

    # ------------------------------------------------------------------ 触发条件
    def _check_class_trigger(self, item_info):
        triggered = item_info.get('class_name') in self.llm_infer_cls
        return triggered, 'class_match'

    def _check_speed_trigger(self, item_info):
        if self.speed_threshold is None:
            return False, 'speed_exceed'
        try:
            speed = float(item_info.get('velocity', 0))
        except (TypeError, ValueError):
            return False, 'speed_exceed'
        return speed > self.speed_threshold, 'speed_exceed'

    def _check_size_trigger(self, item_info):
        if self.size_threshold is None:
            return False, 'size_exceed'
        try:
            w = float(item_info.get('p_w', 0))
            h = float(item_info.get('p_h', 0))
        except (TypeError, ValueError):
            return False, 'size_exceed'
        return (w * h) > self.size_threshold, 'size_exceed'

    def _check_illegal_parking_trigger(self, item_info):
        """车辆目标连续 5 秒速度都≈0；窗口按真实时间计，不依赖帧率。"""
        if item_info.get('class_name') not in self.illegal_parking_cls:
            return False, 'illegal_parking'
        try:
            v = float(item_info.get(self.parking_speed_field, 0) or 0)
        except (TypeError, ValueError):
            return False, 'illegal_parking'      # 速度缺失 → 不判，宁漏勿误

        now = time.monotonic()
        item_id = item_info['id']
        state = self.parking_state.get(item_id)
        if state is None:
            state = {'first_seen': now, 'window': deque(), 'frame': self.frame_counter}
            self.parking_state[item_id] = state
        state['frame'] = self.frame_counter

        state['window'].append((now, v))
        while state['window'] and now - state['window'][0][0] > self.parking_window_secs:
            state['window'].popleft()

        continuous = (now - state['first_seen']) >= self.parking_window_secs
        all_still = all(vv < self.parking_speed_eps for _, vv in state['window'])
        return (continuous and all_still), 'illegal_parking'

    # ------------------------------------------------------------------ 主入口
    def feed(self, frame_id, items_info):
        """喂一帧的 items_info，返回本帧新触发的事件列表。"""
        if not self.enable or not items_info:
            return []

        new_hits = []
        self.frame_counter += 1

        # 1. 过期清理
        for uid in [uid for uid, v in list(self.reported_ids.items())
                    if self.frame_counter - v['frame'] > self.reported_id_max_age]:
            del self.reported_ids[uid]
        for uid in [uid for uid, st in list(self.parking_state.items())
                    if self.frame_counter - st['frame'] > self.parking_state_max_age]:
            del self.parking_state[uid]

        # 2. 更新累计出现帧数
        for item_info in items_info:
            item_id = item_info.get('id')
            if item_id is None:
                continue
            if item_id not in self.id_frame_counts:
                self.id_frame_counts[item_id] = [1, self.frame_counter]
            else:
                self.id_frame_counts[item_id][0] += 1
        for uid in [uid for uid, (_, first_frame) in list(self.id_frame_counts.items())
                    if self.frame_counter - first_frame > self.id_count_max_age]:
            del self.id_frame_counts[uid]

        trigger_checkers = (
            self._check_class_trigger,
            self._check_speed_trigger,
            self._check_size_trigger,
            self._check_illegal_parking_trigger,
        )

        # 3. 四道闸 + 触发条件
        for item_info in items_info:
            item_id = item_info.get('id')
            if item_id is None:
                continue

            if self.id_frame_counts.get(item_id, [0, 0])[0] < self.id_stable_frames:
                continue

            try:
                xy_center = item_info['p_location_xy']
                x_center, y_center = float(xy_center[0]), float(xy_center[1])
            except Exception:
                continue
            if (x_center < self.w_range[0] or x_center > self.w_range[1]
                    or y_center < self.h_range[0] or y_center > self.h_range[1]):
                continue

            try:
                if float(item_info.get('conf', 0)) < self.event_conf_threshold:
                    continue
            except (TypeError, ValueError):
                continue

            already_reported = self.reported_ids.get(item_id, {}).get('event_types', set())
            triggered_this_id = False
            for checker in trigger_checkers:
                triggered, event_type = checker(item_info)
                if not triggered or event_type in already_reported:
                    continue
                new_hits.append(self._build_hit(item_info, event_type, frame_id))
                already_reported.add(event_type)
                triggered_this_id = True
                logger.debug('[judge:%s] ID %s 触发事件 [%s]', self.client_id, item_id, event_type)

            if triggered_this_id:
                self.reported_ids[item_id] = {
                    'event_types': already_reported,
                    'frame': self.frame_counter,
                }
                self.id_frame_counts.pop(item_id, None)

        return new_hits

    def _build_hit(self, item_info, event_type, frame_id):
        triggered_at = datetime.now()
        stamp = triggered_at.strftime('%Y-%m-%d_%H-%M-%S-%f')
        class_name = item_info.get('class_name') or 'unknown'
        event_name = 'itemsID_%s-%s-%s' % (item_info['id'], stamp, class_name)
        return EventHit(
            event_name=event_name,
            item_id=str(item_info['id']),
            class_name=class_name,
            event_type=event_type,
            frame_id=int(frame_id),
            triggered_at=triggered_at,
            item_info=dict(item_info),
        )
