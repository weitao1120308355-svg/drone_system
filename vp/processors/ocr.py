"""
OCR 处理器 - 封装 PaddleOCR / HyperLPR 车牌识别
"""

import re

import cv2
import numpy as np

from vp.logging_config import setup_logger
logger = setup_logger()


class OCR_Processor:
    def __init__(self):
        self.items_states = {}
        self.frame_interval = 30
        self.ocr_model = 'paddle'

        if self.ocr_model == 'paddle':
            from paddleocr import PaddleOCR
            self.paddle_ocr = PaddleOCR(
                use_angle_cls=True,
                lang="ch",
                device='gpu',
            )
        elif self.ocr_model == 'hyperlpr':
            from hyperlpr import HyperLPR_plate_recognition
            self.hyper_ocr = HyperLPR_plate_recognition

        self.save_count = 1
        self.save_flag = False

    def img_save(self, cut_area):
        img_name = f"{self.save_count}.jpg"
        img_dir = 'ocr_img'
        import os
        img_path = os.path.join(img_dir, img_name)
        cv2.imwrite(img_path, cut_area)
        self.save_count += 1

    def __call__(self, orig_img, box, track_id, frame_idx, cp_flag=False):
        if track_id in self.items_states:
            states = self.items_states[track_id]
            last_update_frame = states['last_update_frame']
            last_update_txt = states['txt']

            if frame_idx - last_update_frame < self.frame_interval:
                return last_update_txt
            else:
                new_item_states = self.update_items_states(orig_img, box, frame_idx, cp_flag)
                if new_item_states['txt'] == "":
                    new_item_states['txt'] = last_update_txt
                self.items_states[track_id] = new_item_states
        else:
            new_item_states = self.update_items_states(orig_img, box, frame_idx, cp_flag)
            self.items_states[track_id] = new_item_states

        return self.items_states[track_id]['txt']

    def update_items_states(self, orig_img, box, frame_idx, cp_flag):
        return {
            'last_update_frame': frame_idx,
            'txt': self.get_ocr_txt(orig_img, box, cp_flag),
        }

    def get_ocr_txt(self, orig_img, box, cp_flag):
        x1 = int(box[0] - box[2] / 2)
        x2 = int(box[0] + box[2] / 2)
        y1 = int(box[1] - box[3] / 2)
        y2 = int(box[1] + box[3] / 2)

        ocr_txt = ""
        cut_area = orig_img[y1:y2, x1:x2, :]

        area_size = cut_area.size
        if area_size <= 1000:
            logger.warning("图片裁剪区域过小")
            return ocr_txt
        elif area_size >= 800 * 800:
            logger.warning("图片裁剪区域过大")
            return ocr_txt

        if not np.isfinite(cut_area).all():
            logger.warning("图片存在异常值")
            return ocr_txt

        if np.all(cut_area == 0) or np.all(cut_area == 255):
            logger.warning("图像内容异常")
            return ocr_txt

        if self.save_flag:
            self.img_save(cut_area)

        if self.ocr_model == 'paddle':
            result = self.paddle_ocr(cut_area, cls=True)
            text_info_list = result[1]
            if len(text_info_list) == 0:
                return ocr_txt
            if cp_flag:
                ocr_txt = self.filter_license_plates(text_info_list)
            else:
                ocr_txt = self.filt_alphabet(text_info_list)

        elif self.ocr_model == 'hyperlpr':
            try:
                result = self.hyper_ocr(cut_area)
                text_info_list = result
                if len(result) == 0:
                    return ocr_txt
                ocr_txt = self.filter_len(text_info_list)
            except Exception as e:
                logger.error(f"当前矩阵区域尺寸{cut_area.shape[:2]}")
                logger.error("HyperLPR处理错误: %s", e)
                return ocr_txt

        return ocr_txt

    def filt_alphabet(self, text_info_list):
        total_text = ""
        for text_info in text_info_list:
            text = text_info[0]
            total_text += text + ' '

        pattern = re.compile(
            r'[^\u4e00-\u9fff'
            r'\u3000-\u303f'
            r'\s'
            r'!"#$%&\'()*+,\-./:;<=>?@\[\\\]^_`{|}~'
            r']'
        )
        cleaned = re.sub(pattern, '', total_text)
        return cleaned.strip()

    def is_license_plate(self, s):
        valid_provinces = "京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼"
        s = s.strip().upper()
        if len(s) not in (7, 8) or s[0] not in valid_provinces:
            return False
        pattern_traditional = r'^[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-HJ-NP-Z][A-HJ-NP-Z0-9]{5}$'
        pattern_new_energy = r'^[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-HJ-NP-Z][DF][A-HJ-NP-Z0-9]{5}$'
        return bool(re.match(pattern_traditional, s) or re.match(pattern_new_energy, s))

    def filter_license_plates(self, text_info_list):
        ocr_text = ""
        for text_info in text_info_list:
            text = text_info[0]
            if self.is_license_plate(text):
                ocr_text += text + ' '
        return ocr_text

    def filter_len(self, text_info_list):
        ocr_text = ""
        for text_info in text_info_list:
            text = text_info[0]
            conf = text_info[1]
            if len(text) == 7 or (len(text) == 8 and conf > 0.5):
                ocr_text += text + ' '
        return ocr_text
