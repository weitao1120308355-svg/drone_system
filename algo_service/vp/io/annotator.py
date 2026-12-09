"""
M_Annotator - 基于 ultralytics Annotator 的自定义标注器
支持中文显示、透明度背景框、多行文本绘制
"""

import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFont
from ultralytics.utils.plotting import Annotator, colors
import cv2
from vp.logging_config import setup_logger
logger = setup_logger()

FONT_PATH = "fonts/msyh.ttc"
class M_Annotator(Annotator):
    def __init__(self, im, line_width=None, font_size=None, font=FONT_PATH, pil=False, example="abc"):
        super().__init__(im, line_width, font_size, font, pil, example)
        self.font_size = font_size
        #初始化当前图片的宽高：
        self.img_height, self.img_width = im.shape[:2]

    def update_img(self, im, pil):
        #获取当前图片的宽高
        self.img_height, self.img_width = im.shape[:2]
        if pil:
            self.im = Image.fromarray(im)
            if self.im.mode not in {"RGB", "RGBA"}:
                self.im = self.im.convert("RGB")
            self.draw = ImageDraw.Draw(self.im, "RGBA")
        else:
            self.im = im

    def get_txt_color(self, color, txt_color):
        if self.pil:
            if isinstance(txt_color, tuple) and len(txt_color) == 3:
                return txt_color
            elif isinstance(txt_color, tuple) and len(txt_color) == 4:
                return txt_color[:3]
            return txt_color
        else:
            return txt_color

    def draw_custom_box(
        self,
        box,
        text: str = "",
        color: tuple = (128, 128, 128),
        txt_color: tuple = (255, 255, 255),
        txt_padding=1,
        constant_info_flag=False,
    ):
        txt_color = self.get_txt_color(color, txt_color)

        if isinstance(box, torch.Tensor):
            box = box.tolist()
        elif isinstance(box, np.ndarray):
            box = list(box)

        p1 = (int(box[0]), int(box[1]))

        if self.pil:
            self.draw.rectangle(box, width=self.lw, outline=color)
            if text:
                total_height, max_width = self.get_txt_size(text, line_spacing=1.2, pil=self.pil)

                if p1[0] > self.im.size[0] - max_width:
                    p1 = self.im.size[0] - max_width, p1[1]

                #确定文本的位置是否超出屏幕右边界
                #只需要判断是否超出图像右边界 box_xyxy 左上右下坐标
                if box[2] + max_width > self.img_width:
                    x = int(box[0] - max_width - txt_padding)
                else:
                    x = int(box[2]) + txt_padding

                y = int(box[1]) + txt_padding

                bg_top_left = (x - txt_padding, y - txt_padding)
                bg_bottom_right = (x + max_width + txt_padding * 2, y + total_height + txt_padding * 2)

                x1, y1 = bg_top_left
                x2, y2 = bg_bottom_right

                x1 = np.clip(x1, 0, self.img_width - 1)
                x2 = np.clip(x2, 0, self.img_width - 1)
                y1 = np.clip(y1, 0, self.img_height - 1)
                y2 = np.clip(y2, 0, self.img_height - 1)

                if not constant_info_flag:
                    bg_width = x2 - x1
                    bg_height = y2 - y1

                    if bg_width > 0 and bg_height > 0:
                        bg_layer = Image.new('RGBA', (bg_width, bg_height), (0, 0, 0, 0))
                        bg_draw = ImageDraw.Draw(bg_layer)

                        r, g, b = color
                        alpha = 76
                        if constant_info_flag:
                            alpha = alpha * 2

                        transparent_color = (r, g, b, alpha)
                        bg_draw.rectangle([0, 0, bg_width, bg_height], fill=transparent_color)
                        self.im.paste(bg_layer, (x1, y1), bg_layer)

                self.draw.text(
                    (x, y),
                    text,
                    fill=txt_color,
                    font=self.font if not constant_info_flag else self.font2,
                )

        else:
            total_height, max_width = self.get_txt_size(text, line_spacing=1.3)

            cv2.rectangle(
                self.im, p1, (int(box[2]), int(box[3])), color, thickness=self.lw, lineType=cv2.LINE_AA
            )

            if text:
                y = int(box[1]) + txt_padding

                if box[2] + max_width > self.img_width:
                    x = int(box[0] - max_width - txt_padding)
                else:
                    x = int(box[2]) + txt_padding

                bg_top_left = (x - txt_padding, y - txt_padding)
                bg_bottom_right = (x + max_width + txt_padding * 2, y + total_height + txt_padding * 2)

                x1, y1 = bg_top_left
                x2, y2 = bg_bottom_right

                x1 = np.clip(x1, 0, self.img_width - 1)
                x2 = np.clip(x2, 0, self.img_width - 1)
                y1 = np.clip(y1, 0, self.img_height - 1)
                y2 = np.clip(y2, 0, self.img_height - 1)

                roi = self.im[y1:y2 + 1, x1:x2 + 1]
                overlay = np.zeros_like(roi)
                cv2.rectangle(overlay, (0, 0), (x2 - x1 - 1, y2 - y1 - 1), color, -1)
                alpha = 0.3
                self.im[y1:y2 + 1, x1:x2 + 1] = cv2.addWeighted(overlay, alpha, roi, 1 - alpha, 0)

                current_y = y + self.line_heights[0] + 4
                for i, line in enumerate(self.lines):
                    if line:
                        cv2.putText(self.im, line, (x, current_y),
                                    0, self.sf, txt_color, self.tf, cv2.LINE_AA)
                        current_y += int(self.line_heights[i] * self.line_spacing)

    def get_txt_size(self, text, line_spacing=1.2, pil=False):
        self.line_spacing = line_spacing

        if pil:
            _, text_height = self.font.getsize("A")
        else:
            (_, text_height), _ = cv2.getTextSize("A", 0, self.sf, self.tf)

        lines = text.split('\n')
        self.lines = lines

        max_width = 0
        total_height = 0
        line_heights = []

        for line in lines:
            if line:
                if pil:
                    (line_width, line_height) = self.font.getsize(line)
                else:
                    (line_width, line_height), _ = cv2.getTextSize(line, 0, self.sf, self.tf)
                max_width = max(max_width, line_width)
                line_heights.append(line_height)
            else:
                line_heights.append(text_height)

        self.line_heights = line_heights
        total_height = int((len(lines) - 1) * line_spacing * text_height)

        return total_height, max_width

    def draw_constant_info(self, class_count, avg_speed):
        info_txt = "平均速度:{:.1f} Km/h\n".format(avg_speed)
        box = [0, 0, 1, 1]
        self.font2 = ImageFont.truetype(str(self.font), self.font_size + 16)
        self.draw_custom_box(box=box, text=info_txt, constant_info_flag=True)
