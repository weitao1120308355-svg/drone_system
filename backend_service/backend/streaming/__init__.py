"""单路流的生命周期：从浏览器点「开始」到 video_finished。

- manager    JobManager：7.1~7.4 全流程，含错误码映射与断连清理
- job        StreamJob：一路流的状态机 + 帧管道（WS 只入队，处理在独立线程）
- telemetry  遥测合并：前端数据与算法回传合并后推 drone_position（模块级函数，不是类）
- mock_telemetry  GPS 位置模拟：没真机时生成遥测，走与前端完全相同的链路

导入顺序刻意从底到上（telemetry → mock_telemetry → job → manager），
因为 manager 在模块级就引用了 telemetry，先导入可避免半初始化包的问题。
"""

from . import telemetry
from . import mock_telemetry
from backend.streaming.job import StreamJob, map_items
from backend.streaming.manager import JobManager

__all__ = ['telemetry', 'mock_telemetry', 'StreamJob', 'map_items', 'JobManager']
