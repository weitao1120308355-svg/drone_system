"""
分割处理器 - 封装 YOLO 分割模型
"""

import os

from ultralytics import YOLO


class Segment_Processor:
    def __init__(self):
        self.model_path = os.getenv('VP_SEG_MODEL', r"model_bin/best-seg.engine")
        self.model = YOLO(self.model_path)
        self.seg_interval = 30
        self.cur_frame_idx = 0
        self.last_seg_frame_idx = 0
        self.verbose = False
        self.show_seg = False

    def __call__(self, img):
        result = None
        if self.cur_frame_idx - self.last_seg_frame_idx >= self.seg_interval:
            result = self.model(img, verbose=self.verbose)
            self.last_seg_frame_idx = self.cur_frame_idx

        self.cur_frame_idx += 1
        return result[0] if result is not None else None
