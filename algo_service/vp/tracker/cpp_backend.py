"""C++ ByteTrack 扩展的加载器。

扩展位于 third_party/bytetrack_cpp/（由 setup.py 编译）,产物是
bytetrack_cpp*.pyd / .so。加载失败时返回 None,调用方回退到 Python 实现,
所以没编译扩展的机器也能正常跑。
"""

import sys
from pathlib import Path

from vp.logging_config import setup_logger

logger = setup_logger()

_ROOT = Path(__file__).resolve().parents[2] / "third_party" / "bytetrack_cpp"

_loaded = None
_tried = False


def extension_root() -> Path:
    return _ROOT


def load():
    """返回 bytetrack_cpp 模块；不可用时返回 None（只尝试一次）。"""
    global _loaded, _tried
    if _loaded is not None:
        return _loaded
    if _tried:
        return None
    _tried = True

    root = str(_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        import bytetrack_cpp  # noqa: WPS433 (延迟导入,编译产物可能不存在)
    except Exception as e:  # pragma: no cover - 取决于本机是否编译过
        logger.warning(
            "C++ ByteTrack 不可用(%s: %s), 回退 Python 实现。"
            "如需启用: 在 third_party/bytetrack_cpp 下执行 setup.py build_ext --inplace",
            type(e).__name__, e,
        )
        return None

    _loaded = bytetrack_cpp
    logger.info("C++ ByteTrack 已加载: %s (version=%s)",
                getattr(bytetrack_cpp, "__file__", "?"),
                getattr(bytetrack_cpp, "__version__", "?"))
    return _loaded


def available() -> bool:
    return load() is not None
