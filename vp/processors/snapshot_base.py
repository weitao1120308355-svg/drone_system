"""
事件截图推理器 - 按原始 vp_main9_ollamaAgent.py 实现
事件触发式截图，异步保存到文件系统
"""

import os
import queue
import threading
from datetime import datetime
from queue import Queue
from typing import List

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
    ):
        self.client_id = client_id
        self.base_path = os.getcwd()
        self.save_dir = os.path.join(self.base_path, save_dir, self.client_id)
        if not os.path.exists(self.save_dir):
            os.makedirs(self.save_dir)
        logger.info("[SnapshotReasoner] 初始化, save_dir=%s", self.save_dir)

        self.interval_frames = interval_frames
        self.capture_count = capture_count
        self.video_width = video_width
        self.video_height = video_height

        self.merge = False  # 保存时是否合并大图

        self.ratio = 0.1
        self.w_range = [self.ratio * self.video_width, (1 - self.ratio) * self.video_width]
        self.h_range = [self.ratio * self.video_height, (1 - self.ratio) * self.video_height]

        # 支持触发的类别
        self.llm_infer_cls = {"car", "person", "cleaner"}
        self.event_conf_threshold = 0.6

        # 多事件并行支持
        self.active_events = {}  # 正在保存中的事件
        self.reported_ids = {}   # {id: 添加到reported时的帧号} 防止同一目标重复触发
        self.id_stable_frames = 10   # ID累积出现这么多帧才有资格触发事件
        self.id_frame_counts = {}    # {id: (累积帧数, 首次出现帧号)}
        self.reported_id_max_age = 300   # reported_ids 中ID的有效帧数
        self.id_count_max_age = 600       # id_frame_counts 中ID的有效帧数
        self.frame_counter = 0            # 全局帧计数器

        # 异步保存线程 + 队列
        self.frame_queue = Queue(maxsize=30)
        self._stop_event = threading.Event()
        self.saver_thread = threading.Thread(target=self._saver_worker, daemon=True)
        self.saver_thread.start()
        logger.info("[SnapshotReasoner] 异步LLM推理线程已启动 (client_id=%s)", self.client_id)

    def event_judgment(self, items_info):
        """返回本帧所有可以触发新事件的目标列表"""
        new_events = []

        self.frame_counter += 1

        # 清理已过期的 reported_ids
        expired_ids = [uid for uid, f in list(self.reported_ids.items())
                       if self.frame_counter - f > self.reported_id_max_age]
        for uid in expired_ids:
            del self.reported_ids[uid]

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

        for item_info in items_info:
            if item_info.get('class_name') not in self.llm_infer_cls:
                continue

            item_id = item_info['id']

            # 已上报过（在有效期内）则跳过
            if item_id in self.reported_ids:
                logger.debug("ID %s 已经上报过，不重复触发", item_id)
                continue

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

            new_events.append(item_info)

            if item_id in self.id_frame_counts:
                del self.id_frame_counts[item_id]

        return new_events

    def start_capture(self, items_info=None):
        """检测本帧有哪些新事件需要触发（可多个）"""
        if not items_info:
            return

        new_event_list = self.event_judgment(items_info)

        for item_info in new_event_list:
            item_id = item_info['id']

            cur_time = datetime.now().strftime("%Y-%m-%d_%H-%M-%S-%f")
            event_key = f"itemsID_{item_id}-{cur_time}"
            event_name = f"{event_key}-{item_info['class_name']}"

            self.active_events[event_key] = {
                "event_name": event_name,
                "frame_counter": 0,
                "save_count": 0,
                "item_id": item_id,
                "item_info": item_info,
                "txt_lines": [],
                "frame_list": [],
            }

            self.reported_ids[item_id] = self.frame_counter
            logger.debug("触发新事件! event_key=%s, name=%s", event_key, event_name)

    def on_new_frame(self, frame, items_info_txt_list=None, items_info=None):
        """每帧调用一次，处理所有正在进行中的事件"""
        if not self.active_events:
            return

        to_remove = []

        for event_key, state in list(self.active_events.items()):
            # 先判断是否需要保存，再递增计数器
            if state["frame_counter"] % self.interval_frames == 0:
                state["save_count"] += 1

                img_path = self._save_image(frame, state["event_name"], state["save_count"])
                logger.debug("[%s] 截图成功 %s/%s → %s",
                            event_key, state['save_count'], self.capture_count, img_path)

                if self.merge:
                    state["frame_list"].append(frame)

                # 记录本帧的文本信息
                if items_info_txt_list is not None and items_info is not None:
                    line = ""
                    for item_txt, item_info in zip(items_info_txt_list, items_info):
                        item_txt = item_txt.replace("\n", " ").strip()
                        line += (item_txt + " "
                                f"pixel_location_XY:{item_info['p_location_xy']} "
                                f"pixel_Width:{item_info['p_w']} pixel_Height:{item_info['p_h']} | ")

                    state["txt_lines"].append(line)

                # 检查是否完成
                if state["save_count"] >= self.capture_count:
                    self._save_event_txt(event_key, state)
                    to_remove.append(event_key)
                    logger.debug("[%s] 事件完成，已保存 %d 张图片 + 1 个 txt",
                                event_key, self.capture_count)

                    if self.merge:
                        self.merge_four_frames(frames=state["frame_list"],
                                               event_name=state["event_name"])

                    continue

            state["frame_counter"] += 1

        for key in to_remove:
            self.active_events.pop(key, None)

    def _save_image(self, frame, event_name: str, save_count: int) -> str:
        event_dir = os.path.join(self.save_dir, event_name)
        if not os.path.exists(event_dir):
            os.makedirs(event_dir)

        scale_percent = 50
        width = int(frame.shape[1] * scale_percent / 100)
        height = int(frame.shape[0] * scale_percent / 100)
        dim = (width, height)
        resized_frame = cv2.resize(frame, dim, interpolation=cv2.INTER_AREA)

        filename = os.path.join(event_dir, f"{save_count}.jpg")
        cv2.imwrite(filename, resized_frame)
        return filename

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

    def enqueue_frame(self, items_info, items_info_txt_list, frame):
        """
        主线程调用的入队接口（只接收3个参数，与原始实现一致）
        """
        if items_info is None or frame is None:
            return
        try:
            self.frame_queue.put((items_info, items_info_txt_list, frame))
        except Exception:
            logger.debug("SnapshotReasoner 队列已满，丢弃本帧截图任务")

    def _saver_worker(self):
        """子线程：持续从队列取出帧，执行截图逻辑"""
        logger.debug("[SnapshotReasoner] 子线程启动，等待帧数据...")

        while not self._stop_event.is_set():
            try:
                items_info, items_info_txt_list, frame = self.frame_queue.get(timeout=0.01)
                self.start_capture(items_info)
                self.on_new_frame(frame, items_info_txt_list, items_info)
                self.frame_queue.task_done()
            except queue.Empty:
                continue
            except Exception as e:
                logger.error("[SnapshotReasoner] worker异常: %s", e)
                break

        logger.info("[SnapshotReasoner] 子线程已安全退出")

    def stop(self):
        self._stop_event.set()
        if self.saver_thread.is_alive():
            self.saver_thread.join(timeout=2.0)
        logger.info("[SnapshotReasoner] 异步保存线程已停止")
