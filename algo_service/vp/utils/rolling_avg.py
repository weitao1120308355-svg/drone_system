"""
滚动平均值计算器 - 用于 FPS 等指标的实时统计
"""

from collections import deque


class RollingAverage:
    def __init__(self, max_size):
        self.data = deque(maxlen=max_size)
        self.total = 0.0

    def add_value(self, value):
        if len(self.data) == self.data.maxlen:
            self.total -= self.data[0]
        self.data.append(value)
        self.total += value

    def get_average(self):
        if len(self.data) == 0:
            return 0
        return self.total / len(self.data)

    def clear(self):
        self.data.clear()
        self.total = 0.0
