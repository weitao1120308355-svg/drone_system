"""
事件截图推理器 - 按原始 vp_main9_ollamaAgent.py 实现
事件触发式截图，异步保存到文件系统
"""

import os
import queue
import threading
import time
from collections import deque
from datetime import datetime
from queue import Queue
from typing import List, Optional

import cv2
import numpy as np

from vp.logging_config import setup_logger
logger = setup_logger()


class SnapshotReasoner:
    def __init__(
        self,
        save_dir: str = "snapshots",
        interval_frames: int = 5,
        capture_count: int = 4,
        video_width=1920,
        video_height=1080,
        client_id="None",
        enable=True,
        socketio=None,
    ):
        # LLM 未使能时不生成任何事件（不判断触发、不截图、不存 TXT）
        self.enable = bool(enable)
        self.client_id = client_id
        self._socketio = socketio
        self.base_path = os.getcwd()
        self.save_dir = os.path.join(self.base_path, save_dir, self.client_id)
        os.makedirs(self.save_dir, exist_ok=True)
        logger.info("[SnapshotReasoner] 初始化, save_dir=%s", self.save_dir)
        if not self.enable:
            logger.info("[SnapshotReasoner] LLM 未使能,事件截图功能已禁用（不生成任何事件）")

        self.interval_frames = interval_frames
        self.capture_count = capture_count
        self.video_width = video_width
        self.video_height = video_height

        self.merge = False  # 保存时是否合并大图

        self.ratio = 0.1
        self.w_range = [self.ratio * self.video_width, (1 - self.ratio) * self.video_width]
        self.h_range = [self.ratio * self.video_height, (1 - self.ratio) * self.video_height]

        # 支持触发的类别
        self.llm_infer_cls = {"car", "person", "cleaner", "trash", "truck", "watering truck", "Road cracks", "Road signs"}
        self.event_conf_threshold = 0.4

        # === 新增：速度/尺寸触发阈值，None 表示不启用 ===
        self.speed_threshold = None         # 例如 50.0，单位与 item_info['velocity'] 一致(km/h)
        self.size_threshold = None          # 例如 10000，单位为像素面积 w*h

        # === 违停检测（速度滑动窗口）===
        self.illegal_parking_cls = {"car", "truck", "watering truck"}  # 只针对车辆类
        self.parking_window_secs = 5.0        # 时间窗口(s)：要求持续静止的时长
        self.parking_speed_eps = 0.5          # km/h：速度低于此视为静止(防浮点)
        self.parking_speed_field = 'velocity'  # 速度字段名(以 vision_model 实际写入为准)
        self.parking_state = {}               # {id: {'first_seen':t0,'window':deque[(t,v)],'frame':n}}
        self.parking_state_max_age = 600      # 帧：目标多久没出现就清理其状态

        # 多事件并行支持
        self.active_events = {}
        # === 修改：reported_ids 结构改为 {id: {"event_types": set(), "frame": int}} ===
        self.reported_ids: dict[str, dict] = {}
        self.id_stable_frames = 5
        self.id_frame_counts = {}
        self.reported_id_max_age = 300
        self.id_count_max_age = 600
        self.frame_counter = 0

        # 异步保存线程 + 队列
        self.frame_queue = Queue(maxsize=30)
        self._stop_event = threading.Event()
        self.saver_thread = threading.Thread(target=self._saver_worker, daemon=True)
        self.saver_thread.start()
        logger.info("[SnapshotReasoner] 异步LLM推理线程已启动 (client_id=%s)", self.client_id)

    # === 新增：触发条件检查函数 ===

    def _check_class_trigger(self, item_info: dict) -> tuple[bool, str]:
        """条件1:目标属于指定检测类别"""
        triggered = item_info.get('class_name') in self.llm_infer_cls
        return triggered, 'class_match'

    def _check_speed_trigger(self, item_info: dict) -> tuple[bool, str]:
        """条件2:目标速度超过阈值"""
        if self.speed_threshold is None:
            return False, 'speed_exceed'
        try:
            speed = float(item_info.get('velocity', 0))   # vision_model 实际写入的是 velocity
        except (TypeError, ValueError):
            return False, 'speed_exceed'
        return speed > self.speed_threshold, 'speed_exceed'

    def _check_size_trigger(self, item_info: dict) -> tuple[bool, str]:
        """条件3:目标尺寸(面积)超过阈值"""
        if self.size_threshold is None:
            return False, 'size_exceed'
        try:
            w = float(item_info.get('width', 0))
            h = float(item_info.get('height', 0))
        except (TypeError, ValueError):
            return False, 'size_exceed'
        return (w * h) > self.size_threshold, 'size_exceed'

    def _check_illegal_parking_trigger(self, item_info: dict) -> tuple[bool, str]:
        """条件(违停):车辆目标连续 5s 内速度均≈0。
        per-target 维护速度滑动窗口(按真实时间,不依赖帧率)。
        每帧调用一次,追加一条(时间戳,速度);判定=持续观察满窗口时长 且 窗口内速度全<阈值。"""
        if item_info.get('class_name') not in self.illegal_parking_cls:
            return False, 'illegal_parking'
        try:
            v = float(item_info.get(self.parking_speed_field, 0) or 0)
        except (TypeError, ValueError):
            return False, 'illegal_parking'   # 速度缺失→不判(宁漏勿误)

        now = time.monotonic()
        id_ = item_info['id']
        st = self.parking_state.get(id_)
        if st is None:
            st = {'first_seen': now, 'window': deque(), 'frame': self.frame_counter}
            self.parking_state[id_] = st
        st['frame'] = self.frame_counter

        st['window'].append((now, v))
        while st['window'] and now - st['window'][0][0] > self.parking_window_secs:
            st['window'].popleft()

        continuous = (now - st['first_seen']) >= self.parking_window_secs
        all_still = all(vv < self.parking_speed_eps for _, vv in st['window'])
        return (continuous and all_still), 'illegal_parking'

    def event_judgment(self, items_info):
        """返回本帧所有可以触发新事件的目标列表"""
        new_events = []
        self.frame_counter += 1

        # 清理已过期的 reported_ids
        expired_ids = [uid for uid, v in list(self.reported_ids.items())
                       if self.frame_counter - v["frame"] > self.reported_id_max_age]  # 修改
        for uid in expired_ids:
            del self.reported_ids[uid]

        # 清理已消失(超时未再出现)目标的违停滑动窗口
        expired_parking = [uid for uid, st in list(self.parking_state.items())
                           if self.frame_counter - st["frame"] > self.parking_state_max_age]
        for uid in expired_parking:
            del self.parking_state[uid]

        # 更新ID累积出现帧数
        for item_info in items_info:
            item_id = item_info['id']
            if item_id not in self.id_frame_counts:
                self.id_frame_counts[item_id] = [1, self.frame_counter]
            else:
                self.id_frame_counts[item_id][0] += 1

        # 清理 id_frame_counts 中过期的ID
        expired_ids = [uid for uid, (_, first_frame) in list(self.id_frame_counts.items())
                       if self.frame_counter - first_frame > self.id_count_max_age]
        for uid in expired_ids:
            del self.id_frame_counts[uid]

        # === 新增：触发条件列表，新增条件只需添加对应方法 ===
        trigger_checkers = [
            self._check_class_trigger,
            self._check_speed_trigger,
            self._check_size_trigger,
            self._check_illegal_parking_trigger,
        ]

        for item_info in items_info:
            item_id = item_info['id']

            # ID稳定性检查
            if self.id_frame_counts.get(item_id, [0, 0])[0] < self.id_stable_frames:
                logger.debug("ID %s 出现次数不足(%d/%d帧)，跳过",
                             item_id, self.id_frame_counts.get(item_id, [0, 0])[0], self.id_stable_frames)
                continue

            # 位置判断
            try:
                xy_center = item_info["p_location_xy"]
                x_center, y_center = float(xy_center[0]), float(xy_center[1])
            except Exception:
                continue

            if (x_center < self.w_range[0] or x_center > self.w_range[1] or
                    y_center < self.h_range[0] or y_center > self.h_range[1]):
                logger.debug("ID %s 位置判定不合格", item_id)
                continue

            # 置信度判断
            if float(item_info.get('conf', 0)) < self.event_conf_threshold:
                logger.debug("ID %s 置信度不足", item_id)
                continue

            # === 修改：逐一检查各触发条件 ===
            already_reported = self.reported_ids.get(item_id, {}).get("event_types", set())
            triggered_this_id = False

            for checker in trigger_checkers:
                triggered, event_type = checker(item_info)
                if not triggered:
                    continue
                if event_type in already_reported:
                    logger.debug("ID %s 已因 [%s] 上报过，跳过", item_id, event_type)
                    continue

                event = {**item_info, 'event_type': event_type}
                new_events.append(event)
                already_reported.add(event_type)
                triggered_this_id = True
                logger.debug("ID %s 触发事件 [%s]", item_id, event_type)

            if triggered_this_id:
                self.reported_ids[item_id] = {
                    "event_types": already_reported,
                    "frame": self.frame_counter
                }
                self.id_frame_counts.pop(item_id, None)

        return new_events

    def start_capture(self, items_info=None):
        if not self.enable:
            return
        if not items_info:
            return

        new_event_list = self.event_judgment(items_info)

        for item_info in new_event_list:
            item_id = item_info['id']
            event_type = item_info.get('event_type', 'unknown')

            triggered_at = datetime.now()
            cur_time = triggered_at.strftime("%Y-%m-%d_%H-%M-%S-%f")
            event_key = f"itemsID_{item_id}-{cur_time}"
            event_name = f"{event_key}-{item_info['class_name']}"  # 恢复原始格式，不拼 event_type

            self.active_events[event_key] = {
                "event_name": event_name,
                "timestamp": triggered_at,
                "frame_counter": 0,
                "save_count": 0,
                "item_id": item_id,
                "item_info": item_info,
                "event_type": event_type,   # 单独存，不混入 event_name
                "txt_lines": [],
                "frame_list": [],
            }

            logger.debug("触发新事件! event_key=%s, name=%s, type=%s",
                        event_key, event_name, event_type)

    def on_new_frame(self, frame, items_info_txt_list=None, items_info=None):
        """每帧调用一次，处理所有正在进行中的事件"""
        if not self.enable:
            return
        if not self.active_events:
            return

        for event_key, state in list(self.active_events.items()):
            if state["frame_counter"] % self.interval_frames == 0:
                save_count = state["save_count"] + 1
                img_path = self._save_image(frame, state["event_name"], save_count)
                if img_path is None:
                    state["frame_counter"] += 1
                    continue
                state["save_count"] = save_count
                logger.debug("[%s] 截图成功 %s/%s → %s",
                             event_key, state['save_count'], self.capture_count, img_path)

                if self.merge:
                    state["frame_list"].append(frame)

                if items_info_txt_list is not None and items_info is not None:
                    line = ""
                    for item_txt, item_info in zip(items_info_txt_list, items_info):
                        item_txt = item_txt.replace("\n", " ").strip()
                        line += (item_txt + " "
                                 f"pixel_location_XY:{item_info['p_location_xy']} "
                                 f"pixel_Width:{item_info['p_w']} pixel_Height:{item_info['p_h']} | ")
                    state["txt_lines"].append(line)

                if state["save_count"] >= self.capture_count:
                    self._finish_event(event_key, state)
                    self.active_events.pop(event_key, None)
                    continue

            state["frame_counter"] += 1

    def _finish_event(self, event_key: str, state: dict):
        """保存已拿到的截图对应的检测信息，再登记事件供分析器读取。"""
        self._save_event_txt(event_key, state)
        if self.merge and len(state['frame_list']) == 4:
            try:
                self.merge_four_frames(frames=state['frame_list'], event_name=state['event_name'])
            except cv2.error as error:
                logger.warning("[%s] 合并截图失败，仍保留原始截图: %s", event_key, error)
        self._record_event_to_db(event_key, state)
        logger.debug("[%s] 事件收尾，已保存 %d 张截图", event_key, state['save_count'])

    def _save_image(self, frame, event_name: str, save_count: int) -> Optional[str]:
        event_dir = os.path.join(self.save_dir, event_name)
        if not os.path.exists(event_dir):
            os.makedirs(event_dir)

        scale_percent = 50
        width = int(frame.shape[1] * scale_percent / 100)
        height = int(frame.shape[0] * scale_percent / 100)
        dim = (width, height)
        resized_frame = cv2.resize(frame, dim, interpolation=cv2.INTER_AREA)

        filename = os.path.join(event_dir, f"{save_count}.jpg")
        if cv2.imwrite(filename, resized_frame):
            return filename
        logger.warning("截图写入失败: %s", filename)
        return None

    def merge_four_frames(
        self,
        frames: List[np.ndarray],
        event_name: str,
        spacing: int = 10,
    ) -> bool:
        """将4个 frame 拼接成 2x2 网格大图并保存"""
        event_dir = os.path.join(self.save_dir, event_name)
        output_path = os.path.join(event_dir, "merge_img.jpg")

        if len(frames) != 4:
            raise ValueError("必须传入正好4个 frame")

        resized_frames = []
        for frame in frames:
            scale_percent = 50
            width = int(frame.shape[1] * scale_percent / 100)
            height = int(frame.shape[0] * scale_percent / 100)
            resized = cv2.resize(frame, (width, height), interpolation=cv2.INTER_AREA)
            resized_frames.append(resized)

        h, w = resized_frames[0].shape[:2]
        big_h = h * 2 + spacing
        big_w = w * 2 + spacing

        if len(resized_frames[0].shape) == 3:
            channels = resized_frames[0].shape[2]
            merged = np.zeros((big_h, big_w, channels), dtype=np.uint8)
        else:
            merged = np.zeros((big_h, big_w), dtype=np.uint8)

        positions = [
            (0, 0),
            (0, w + spacing),
            (h + spacing, 0),
            (h + spacing, w + spacing),
        ]

        for frame, (y, x) in zip(resized_frames, positions):
            if frame.shape[:2] != (h, w):
                frame = cv2.resize(frame, (w, h))
            merged[y:y + h, x:x + w] = frame

        return cv2.imwrite(output_path, merged)

    def _save_event_txt(self, event_key: str, state: dict):
        """事件完成时，在事件目录下生成 txt 文件"""
        event_name = state["event_name"]
        event_dir = os.path.join(self.save_dir, event_name)
        txt_path = os.path.join(event_dir, f"{event_name}.txt")

        try:
            with open(txt_path, "w", encoding="utf-8") as f:
                for line in state.get("txt_lines", []):
                    f.write(line + "\n")
            logger.debug("[%s] 事件信息TXT已保存 → %s (%d 行)",
                         event_key, txt_path, len(state['txt_lines']))
        except Exception as e:
            logger.error("[%s] 保存TXT失败: %s", event_key, e)

    def _build_attributes(self, item_info: dict) -> dict:
        """从 item_info 里抽取类别专属属性,统一放进 attributes(JSON)。
        只取确实存在的键,没有的自动跳过 —— 不同类别放不同键。"""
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
        return attrs

    def _emit_event_created(self, category, folder):
        """事件落库后推送给对应客户端（room=client_id），前端 feed 立即刷新。"""
        try:
            if self._socketio is not None:
                self._socketio.emit('event_created', {
                    'client_id': self.client_id,
                    'category': category,
                    'folder': folder,
                }, room=self.client_id)
        except Exception as ex:
            logger.debug("[emit] event_created 推送失败: %s", ex)

    def _record_event_to_db(self, event_key: str, state: dict):
        """事件完成时写入 Event 表。
        只填此刻能确定的字段;is_real/severity/suggestion/analyze_result
        留空,待 VLM 分析完成后回填(下一步实现)。"""
        from vp.db import Event, SessionLocal  # 延迟导入,避免启动期循环依赖

        item_info = state.get("item_info") or {}
        category = item_info.get('class_name')
        item_id = state.get('item_id')

        try:
            det_conf = float(item_info.get('conf', 0) or 0)
        except (TypeError, ValueError):
            det_conf = None

        event_name = state.get('event_name')
        image_path = os.path.join('snapshots', self.client_id, event_name, '1.jpg') \
            if event_name else None

        geo = item_info.get('geo') or {}
        attrs = self._build_attributes(item_info)
        event_type = state.get('event_type')
        if event_type:   # 触发类型(如 class_match / illegal_parking)塞进 attributes,便于在库里区分
            attrs['event_type'] = event_type
        e = Event(
            session_id=self.client_id,
            trigger_id=str(item_id) if item_id is not None else None,
            timestamp=state['timestamp'],
            category=category,
            det_confidence=det_conf,
            image_path=image_path,
            attributes=attrs,
            lat=geo.get('lat'),
            lon=geo.get('lon'),
            alt_m=geo.get('alt_m'),
            h_acc_m=geo.get('h_acc_m'),
            v_acc_m=geo.get('v_acc_m'),
        )

        db = SessionLocal()
        try:
            db.add(e)
            db.commit()
            logger.info("[DB] 事件已入库 id=%s cat=%s session=%s attrs=%s",
                        e.id, category, self.client_id, e.attributes)
            self._emit_event_created(category, event_name)
            # 经纬度链路的成功信号：从这行直接判断 geo 链路通没通
            if e.lat is not None and e.lon is not None:
                logger.info("[DB] geo id=%s lat=%.6f lon=%.6f alt_m=%s h_acc=%s m v_acc=%s m",
                            e.id, e.lat, e.lon, e.alt_m, e.h_acc_m, e.v_acc_m)
            else:
                logger.info("[DB] geo id=%s geo=none（遥测缺 lat/lon/heading 或该框像素未映射到地面）", e.id)
        except Exception as ex:
            db.rollback()
            logger.error("[DB] 事件入库失败 event_key=%s: %s", event_key, ex)
        finally:
            db.close()

    def enqueue_frame(self, items_info, items_info_txt_list, frame):
        """主线程调用的入队接口"""
        if items_info is None or frame is None or self._stop_event.is_set():
            return
        try:
            self.frame_queue.put((items_info, items_info_txt_list, frame))
        except Exception:
            logger.debug("SnapshotReasoner 队列已满，丢弃本帧截图任务")

    def _saver_worker(self):
        """子线程：持续从队列取出帧，执行截图逻辑"""
        logger.debug("[SnapshotReasoner] 子线程启动，等待帧数据...")

        while True:
            try:
                items_info, items_info_txt_list, frame = self.frame_queue.get(timeout=0.01)
            except queue.Empty:
                if self._stop_event.is_set():
                    break
                continue
            try:
                self.start_capture(items_info)
                self.on_new_frame(frame, items_info_txt_list, items_info)
            except Exception as e:
                logger.error("[SnapshotReasoner] worker异常: %s", e)
                break
            finally:
                self.frame_queue.task_done()

        # 视频最后几帧可能不足以凑满四张，保留已实际写入的截图并登记事件。
        for event_key, state in self.active_events.items():
            if state['save_count']:
                self._finish_event(event_key, state)
        self.active_events.clear()

        logger.info("[SnapshotReasoner] 子线程已安全退出")

    def stop(self):
        self._stop_event.set()
        if self.saver_thread.is_alive():
            self.saver_thread.join()
        logger.info("[SnapshotReasoner] 异步保存线程已停止")
