"""
检测处理器 - 封装 YOLO 检测模型和目标追踪器
"""

import os
import threading
import time
import numpy as np
import torch
from ultralytics import YOLO

from vp.logging_config import setup_logger
logger = setup_logger()


class Detect_Processor:
    def __init__(self):
        self.model_path = os.getenv(
            'VP_DETECT_MODEL',
            r"runs\detect\train61\weights\best_batch8.engine",
        )
        self.model = YOLO(self.model_path)
        self.tracker_process = Custom_Tracker()
        self.det_interval = 1
        self.cur_frame_idx = 0
        self.last_det_frame_idx = 0
        self.verbose = False
        self.show_det = True
        self.class_filted = False
        self.class_list = [2, 7]
        self.conf = 0.5

        self.CN_Classes = {
            0: '垃圾',
            1: '行人',
            2: '环卫工人',
            3: '环卫垃圾车',
            4: '环卫洒水车',
            5: '汽车',
            6: '卡车',
            7: '道路裂缝',
            8: '交通标识',
            9: '渣土',
        }

    def __call__(self, img):
        result = None
        if self.cur_frame_idx - self.last_det_frame_idx >= self.det_interval:
            if self.class_filted:
                result = self.model.predict(
                    img, verbose=False, conf=self.conf, classes=self.class_list
                )
                self.tracker_process(result)
            else:
                result = self.model.predict(
                    img, verbose=False, conf=self.conf
                )
                self.tracker_process(result)

            self.last_det_frame_idx = self.cur_frame_idx

        self.cur_frame_idx += 1
        return result if result is not None else None


class Custom_Tracker:
    def __init__(self):
        from ultralytics.utils.checks import check_yaml
        from ultralytics.utils import YAML, IterableSimpleNamespace
        from vp.tracker.bytetracker import BYTETracker  #改进之后的ByteTracker

        tracker_cfg_path = check_yaml('bytetrack.yaml')
        cfg = IterableSimpleNamespace(**YAML.load(tracker_cfg_path))
        self.tracker = BYTETracker(args=cfg, frame_rate=30)

        self.total_process_frame = 0
        self.track_enable = True

    def __call__(self, detect_result):
        start_time = time.time()

        if self.track_enable:
            for i, result in enumerate(detect_result):
                tracker = self.tracker
                det = result.boxes.cpu().numpy()
                tracks = tracker.update(det, result.orig_img, getattr(result, "feats", None))
                if len(tracks) == 0:
                    continue
                idx = tracks[:, -1].astype(int)
                detect_result[i] = result[idx]
                update_args = {"boxes": torch.as_tensor(tracks[:, :-1])}
                detect_result[i].update(**update_args)
                self.total_process_frame += 1

        end_time = time.time()
        logger.debug("tracker duration: %.2f ms", (end_time - start_time) * 1e3)

    def stop(self):
        self.running = False


class CppTracker:
    def __init__(self):
        import byte_tracker

        self.tracker = byte_tracker.BYTETracker(frame_rate=30, track_buffer=30)
        self.total_process_frame = 0
        self.track_enable = True

    def __call__(self, detect_result):
        start_time = time.time()

        if self.track_enable:
            for i, result in enumerate(detect_result):
                det = result.boxes.cpu().numpy()
                det_box_xyxy = det.xyxy
                conf = det.conf[np.newaxis, :]
                cls = det.cls[np.newaxis, :]
                cls_conf = np.concatenate((cls, conf), axis=0).T
                track_input = np.concatenate((cls_conf, det_box_xyxy), axis=1)
                tracks = self.tracker.update(track_input)

                if len(tracks) == 0:
                    continue
                tracks = np.array(tracks)
                idx = tracks[:, -1].astype(int)
                detect_result[i] = result[idx]
                update_args = {"boxes": torch.as_tensor(tracks[:, :-1])}
                detect_result[i].update(**update_args)
                self.total_process_frame += 1

        end_time = time.time()
        logger.debug("tracker duration: %.2f ms", (end_time - start_time) * 1e3)

    def stop(self):
        self.running = False
