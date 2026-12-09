"""
vp.io - 图像/视频 IO 工具模块

注意：算法服务不写本地视频文件（录像归后端），故这里没有 VideoWriter。
"""

from vp.io.async_stream_encoder import AsyncStreamEncoder
from vp.io.annotator import M_Annotator
from vp.io.fast_annotator import FastAnnotator

__all__ = ['AsyncStreamEncoder', 'M_Annotator', 'FastAnnotator']
