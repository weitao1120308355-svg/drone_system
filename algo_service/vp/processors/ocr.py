"""
OCR 处理器 - PaddleOCR 客户端（识别在独立进程，见 vp/runtime/ocr_service.py）

为什么不在视觉进程里直接跑 paddle：
  1) paddle 初始化会把进程 OMP 线程数改成 1，连带把 cv2/torch 并行度压到单线程；
  2) 单次识别在 CPU 上要几百毫秒，且长时间占用 GIL，同步跑会把后处理线程拖死
     （实测单路 81fps -> 36fps，改成异步线程也救不回来，因为 GIL 是进程级的）。
放到独立进程后：视觉进程不 import paddle，识别慢只影响文字刷新延迟，不影响出帧。

对外接口保持不变：ocr(text_img=None 之外) 的 __call__(orig_img, box, track_id, frame_idx)
返回"上一次识别到的文本"，首次为空。
"""

import os
import time

import cv2

from vp.logging_config import setup_logger

logger = setup_logger()


class OCR_Processor:
    """每路视频一个实例：缓存按 track_id 分开，识别请求走共享的 OCR 子进程。"""

    def __init__(self, queue_size=16):
        from vp.runtime import ocr_service

        self.items_states = {}
        self.frame_interval = 30                       # 同一目标至少隔多少帧重新识别
        # 限流按**目标**计（不是按实例）：否则多目标同帧出现时，
        # 先提交的占满时间窗口，后面的目标每一帧都撞在窗口里、永远排不上队，
        # 表现为这些目标的文本一直是空（实测 3 个标牌目标有 2 个完全没识别过）。
        self.min_submit_interval = float(os.getenv('VP_OCR_MIN_INTERVAL', 0.5))
        # 提交后等结果的最长时间：超过就认为结果丢了，允许重新提交。
        # 没有这个兜底，一次提交失败/丢结果会让该目标永久停在空文本。
        self.pending_timeout = float(os.getenv('VP_OCR_PENDING_TIMEOUT', 3.0))
        # OCR 队列积压上限：积压太多会让结果回来时目标已经变了，宁可这帧不识别
        self.max_backlog = int(os.getenv('VP_OCR_MAX_BACKLOG', 4))
        # 新目标首次识别时同步等结果的最长时间（秒）。
        # 旧版是同步识别，目标一出画面就有文字；异步化后首帧只能是空串，
        # 等结果回来的这段时间该目标的事件文本是空的。这里只对新目标等一次，
        # 既保留异步的吞吐优势，又让 plate 的时序与旧版一致。
        self.first_wait = float(os.getenv('VP_OCR_FIRST_WAIT', 0.4))
        self.ocr_model = 'paddle'
        self.save_count = 1
        self.save_flag = False

        self._client = ocr_service.get_client()
        self._key_prefix = f"{id(self)}-"
        self._last_submit_by_key = {}

    # ---------------------------------------------------------------- 对外
    def __call__(self, orig_img, box, track_id, frame_idx, cp_flag=False):
        key = f"{self._key_prefix}{track_id}-{int(bool(cp_flag))}"
        now_ts = time.time()

        # 1) 先看后台是否算完了
        texts = self._client.take(key)
        if texts is not None:
            state = self.items_states.get(track_id)
            new_txt = self._format(texts, cp_flag)
            logger.debug("OCR 结果到达: track=%s raw=%d 条 -> %r", track_id, len(texts), new_txt)
            self.items_states[track_id] = {
                'last_update_frame': frame_idx,
                'txt': new_txt or (state or {}).get('txt', ''),   # 识别为空时保留旧值（与旧版一致）
                'pending': False,
                'pending_at': 0.0,
            }
            return self.items_states[track_id]['txt']

        state = self.items_states.get(track_id)
        if state is None:
            state = {'last_update_frame': -(10 ** 9), 'txt': '', 'pending': False, 'pending_at': 0.0}
            self.items_states[track_id] = state


        # 2) 等结果超时兜底：子进程没响应/结果丢失时不把该目标锁死
        if state['pending'] and now_ts - state['pending_at'] > self.pending_timeout:
            state['pending'] = False

        # 3) 结果还没回来：继续用旧值
        if state['pending']:
            return state['txt']

        # 4) 缓存足够新（同一目标 30 帧内不重复识别）
        if frame_idx - state['last_update_frame'] < self.frame_interval:
            return state['txt']

        # 5) 提交识别；pending 只在提交成功时置位，
        #    被限流/裁剪非法挡掉的目标下一帧还能继续尝试
        if self._submit(orig_img, box, track_id, key, cp_flag):
            state['last_update_frame'] = frame_idx
            state['pending'] = True
            state['pending_at'] = now_ts
            # 还没拿到过文字的目标：在这里等一次结果，避免出现"目标在画面里
            # 但 plate 为空"的窗口（旧版同步识别不会出现这种情况）
            if self.first_wait > 0 and not state['txt']:
                deadline = time.time() + self.first_wait
                while time.time() < deadline:
                    texts = self._client.take(key)
                    if texts is not None:
                        new_txt = self._format(texts, cp_flag)
                        state['txt'] = new_txt or ''
                        state['pending'] = False
                        state['pending_at'] = 0.0
                        state['last_update_frame'] = frame_idx
                        break
                    time.sleep(0.02)
        return state['txt']

    # ---------------------------------------------------------------- 内部
    def _submit(self, orig_img, box, track_id, key, cp_flag):
        now = time.time()
        # 按目标限流：不同目标各自独立计时，避免被同一目标占满窗口
        if now - self._last_submit_by_key.get(key, 0.0) < self.min_submit_interval:
            logger.debug("OCR 限流: track=%s", track_id)
            return False
        # 队列积压太多时跳过本次：结果回来时目标可能已经移出画面，识别就没意义了
        if self._client.backlog() > self.max_backlog:
            logger.debug("OCR 积压 %d, 跳过本次提交: track=%s",
                         self._client.backlog(), track_id)
            return False
        crop = self._crop(orig_img, box)
        if crop is None:
            logger.debug("OCR 裁剪无效, 跳过: track=%s box=%s", track_id,
                         [round(float(v), 1) for v in box])
            return False
        if self._client.submit(key, crop, cp_flag):
            self._last_submit_by_key[key] = now
            # 防止字典随 track_id 无限增长
            if len(self._last_submit_by_key) > 512:
                self._last_submit_by_key.clear()
                self._last_submit_by_key[key] = now
            logger.debug("OCR 提交成功: track=%s key=%s", track_id, key)
            return True
        logger.debug("OCR 提交失败(队列满/子进程不可用): track=%s", track_id)
        return False

    def _format(self, text_info_list, cp_flag):
        if not text_info_list:
            return ""
        if cp_flag:
            return self.filter_license_plates(text_info_list)
        return self.filt_alphabet(text_info_list)

    def _crop(self, orig_img, box):
        """按框裁剪并做合法性检查，返回 numpy 拷贝；不合法返回 None。"""
        import numpy as np

        x1 = int(box[0] - box[2] / 2)
        x2 = int(box[0] + box[2] / 2)
        y1 = int(box[1] - box[3] / 2)
        y2 = int(box[1] + box[3] / 2)

        cut_area = orig_img[y1:y2, x1:x2, :]
        area_size = cut_area.size
        if area_size <= 1000:
            logger.warning("图片裁剪区域过小")
            return None
        elif area_size >= 800 * 800:
            logger.warning("图片裁剪区域过大")
            return None
        if not np.isfinite(cut_area).all():
            logger.warning("图片存在异常值")
            return None
        if np.all(cut_area == 0) or np.all(cut_area == 255):
            logger.warning("图像内容异常")
            return None
        if self.save_flag:
            self.img_save(cut_area)
        return np.ascontiguousarray(cut_area)

    def img_save(self, cut_area):
        img_name = f"{self.save_count}.jpg"
        img_dir = 'ocr_img'
        img_path = os.path.join(img_dir, img_name)
        cv2.imwrite(img_path, cut_area)
        self.save_count += 1

    # ---- 文本清洗（保持原有规则）----
    def filt_alphabet(self, text_info_list):
        import re

        total_text = ""
        for text_info in text_info_list:
            total_text += text_info[0] + ' '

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
        import re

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
            if self.is_license_plate(text_info[0]):
                ocr_text += text_info[0] + ' '
        return ocr_text

    def filter_len(self, text_info_list):
        ocr_text = ""
        for text_info in text_info_list:
            text, conf = text_info[0], text_info[1]
            if len(text) == 7 or (len(text) == 8 and conf > 0.5):
                ocr_text += text + ' '
        return ocr_text

    def stop(self):
        pass
