"""
vp.processors - 视觉模型处理器模块

只放推理相关的处理器：检测、分割、OCR。
事件判定、截图、入库已归后端（backend/events），不在本包内。
"""

from vp.processors.detector import Detect_Processor, Custom_Tracker, CppTracker
from vp.processors.segmentor import Segment_Processor
from vp.processors.ocr import OCR_Processor

__all__ = [
    'Detect_Processor', 'Custom_Tracker', 'CppTracker',
    'Segment_Processor',
    'OCR_Processor',
]
