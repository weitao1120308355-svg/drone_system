"""日志适配：转发 vp.logging_config。

这是唯一在模块级直接 import vp 的适配器，原因有两个：
- logger 必须在模块导入时就能建出来，不能延迟；
- vp.logging_config 只依赖标准库，不加载 torch / 数据库，导入成本可以忽略。
"""

from vp.logging_config import configure_process_logging, setup_logger

__all__ = ['configure_process_logging', 'setup_logger']
