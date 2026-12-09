"""
FastAnnotator - 面向高目标密度的轻量标注器。

与 M_Annotator（继承 ultralytics Annotator,逐目标走 PIL 全帧绘制）相比,这里做了三件事：

1. 不再整帧往返 PIL：框和标牌背景直接用 cv2 画在原 ndarray 上,
   省掉每帧 Image.fromarray + np.asarray 两次 1080p 全帧拷贝（实测约 5.4ms/帧,与目标数无关）。
2. 文字按“行”缓存成小 sprite：同一行文字只在首次出现时用 PIL 渲染一次,
   之后每帧只是把预乘好掩码的小图 cv2.copyTo 到目标 ROI（约 10-20us/行）。
   实测每目标 620us -> 150~190us（5 行）/ 70~120us（2 行）。
3. 半透明底衬用一次 cv2.addWeighted 完成,不再每个目标 new 一张 RGBA 图层再 paste。

用法:
    ann = FastAnnotator("fonts/msyh.ttc", font_size=20)
    ann.draw(frame, xyxy, ["car#12", "32.4 Km/h"], color=(0, 0, 255))
frame 为 BGR ndarray,原地修改,函数返回同一个 frame（无需再做 ndarray->PIL->ndarray）。
"""

import os
from collections import OrderedDict

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from vp.logging_config import setup_logger

logger = setup_logger()

# 项目根目录（本文件在 vp/io/ 下）,用于把相对字体路径解析成绝对路径,
# 避免“从别的目录启动服务就找不到字体”。
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 字体回退链：项目内字体 -> 系统字体 -> PIL 内置点阵字体
_FONT_FALLBACKS = ("fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttc", "msyh.ttc")


def _load_font(font_path, font_size):
    """直接问 PIL 要字体。

    注意：不要走 ultralytics 的 check_font()——它只认自己目录下的字体名,
    传相对路径会返回 None,随后 ImageFont.truetype(None) 抛异常并被静默降级成
    ImageFont.load_default()（点阵字体,没有中文字形）,于是中文全变成豆腐块。
    """
    candidates = [font_path, *_FONT_FALLBACKS] if font_path else list(_FONT_FALLBACKS)
    resolved = []
    for path in candidates:
        if not path:
            continue
        resolved.append(path)
        if not os.path.isabs(path):
            resolved.append(os.path.join(_PROJECT_ROOT, path))  # 相对路径按项目根解析
    for path in resolved:
        try:
            return ImageFont.truetype(str(path), font_size)
        except OSError:
            continue
    logger.error("字体加载失败(候选: %s),中文将无法正常显示", candidates)
    return ImageFont.load_default()


class FastAnnotator:
    def __init__(
        self,
        font_path="fonts/msyh.ttc",
        font_size=20,
        alpha=76,
        line_gap=2,
        padding=2,
        lw=2,
        cache_size=512,
    ):
        """cache_size 按条数上限控制内存：单条 sprite 约 15KB,512 条约 8MB。
        静态行（类别/Id/位置）每帧都命中,不会被速度行的翻新挤出去（LRU）。"""
        self.font = _load_font(font_path, font_size)
        self.font_size = font_size
        self.alpha = alpha / 255.0
        self.line_gap = line_gap
        self.padding = padding
        self.lw = lw
        self.line_h = font_size + 6
        self.cache_size = cache_size
        self._sprite_cache = OrderedDict()

    # ---------------- 内部: 行 sprite ----------------
    def _line_sprite(self, text):
        """取（或渲染并缓存）一行文字的 sprite: (bgr小图, 二值掩码, w, h)。"""
        sprite = self._sprite_cache.get(text)
        if sprite is not None:
            self._sprite_cache.move_to_end(text)
            return sprite

        bbox = self.font.getbbox(text or " ")
        w = max(1, bbox[2] + 2 * self.padding)
        h = self.line_h
        # 白字画在透明底上：白色三通道一致,RGBA->BGR 不会串色
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ImageDraw.Draw(img).text(
            (self.padding - bbox[0], self.padding - bbox[1]),
            text,
            fill=(255, 255, 255, 255),
            font=self.font,
        )
        arr = np.asarray(img)
        sprite = (
            np.ascontiguousarray(arr[:, :, :3]),
            np.where(arr[:, :, 3] > 0, 255, 0).astype(np.uint8),
            w,
            h,
        )
        self._sprite_cache[text] = sprite
        if len(self._sprite_cache) > self.cache_size:
            self._sprite_cache.popitem(last=False)
        return sprite

    # ---------------- 对外: 画一个目标 ----------------
    def draw(self, frame, xyxy, lines, color, lw=None):
        """画一个框 + 右侧（放不下则左侧）标牌。frame 原地修改并返回。

        xyxy: (x1, y1, x2, y2) 像素坐标,可为 numpy/torch 转出来的数组
        lines: list[str] 或 "多行\\n文本"；为空则只画框
        color: BGR 三元组
        """
        H, W = frame.shape[:2]
        x1, y1, x2, y2 = (int(v) for v in xyxy[:4])
        cx1, cy1 = max(0, x1), max(0, y1)
        cx2, cy2 = min(W - 1, x2), min(H - 1, y2)
        if cx2 > cx1 and cy2 > cy1:
            cv2.rectangle(frame, (cx1, cy1), (cx2, cy2), color, lw or self.lw, cv2.LINE_AA)

        if isinstance(lines, str):
            lines = lines.split("\n")
        if not lines:
            return frame
        lines = [ln for ln in lines if ln]
        if not lines:
            return frame

        sprites = [self._line_sprite(ln) for ln in lines]
        box_w = max(s[2] for s in sprites) + 2 * self.padding
        box_h = sum(s[3] for s in sprites) + self.line_gap

        tx = x2 + 2
        if tx + box_w > W:                       # 右边放不下就翻到左边
            tx = x1 - box_w - 2
        tx = max(0, min(tx, W - 1))
        ty = max(0, min(y1, H - box_h))

        # 半透明底衬: 一次 addWeighted
        bx1, by1 = min(tx + box_w, W), min(ty + box_h, H)
        if bx1 > tx and by1 > ty:
            roi = frame[ty:by1, tx:bx1]
            bg = np.empty_like(roi)
            bg[:] = color
            cv2.addWeighted(roi, 1.0 - self.alpha, bg, self.alpha, 0, roi)

        # 逐行贴字（带裁剪,标牌贴近边界时也不会越界）
        cursor_y = ty + 1
        for bgr, mask, w, h in sprites:
            fx, fy = tx + self.padding, cursor_y
            sx = max(0, -fx)
            sy = max(0, -fy)
            dx = max(fx, 0)
            dy = max(fy, 0)
            ww = min(w - sx, W - dx)
            hh = min(h - sy, H - dy)
            if ww > 0 and hh > 0:
                cv2.copyTo(
                    bgr[sy:sy + hh, sx:sx + ww],
                    mask[sy:sy + hh, sx:sx + ww],
                    frame[dy:dy + hh, dx:dx + ww],
                )
            cursor_y += h
        return frame
