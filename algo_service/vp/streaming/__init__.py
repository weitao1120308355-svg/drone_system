"""
vp.streaming - 流媒体服务模块

这里用模块级 __getattr__ 延迟导入：
  - 旧代码 `from vp.streaming import stream_service` 照常可用；
  - 避免 vp.io → vp.streaming → vp.streaming.service → vp.io 的循环导入
    （算法服务单独 import vp.io.async_stream_encoder 时就会踩到）。
"""

_LAZY = {
    'StreamService': ('vp.streaming.service', 'StreamService'),
    'stream_service': ('vp.streaming.service', 'stream_service'),
    'VisionModel': ('vp.streaming.vision_model', 'VisionModel'),
}

__all__ = ['StreamService', 'stream_service', 'VisionModel']


def __getattr__(name):
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module 'vp.streaming' has no attribute {name!r}")
    from importlib import import_module
    module = import_module(target[0])
    return getattr(module, target[1])
