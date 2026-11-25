"""
PerfSampler - 热路径耗时采样器

用途：把"每一帧都写一条日志"改成"每 N 秒汇总一条"。

为什么需要它：5 路视频 × 30fps,旧实现每帧要写 capture/render/write/encoder/post
等 5~7 条 DEBUG 日志（约 1000 行/秒）,日志格式化 + 文件写入 + handler 锁全部发生在
推理/后处理线程里,本身就变成 GIL 上的竞争点；单文件一天能涨到 GB 级。

用法（热路径只做一次 deque.append,无 I/O）：
    stats.add("capture", 18.2)          # 采样一个耗时
    stats.count("frames")               # 计数
    stats.gauge("queue", 3)             # 记录最新值
    # 后台线程每 interval 秒输出一行：
    # [perf] client=xxx 10.0s | frames=298(29.8/s) drop=0 | capture p50=17.6 p95=61.0 max=79.9 | ...
"""

import threading
import time
from collections import OrderedDict, deque

from vp.logging_config import setup_logger

logger = setup_logger('vp.streaming.perf')


class PerfSampler:
    def __init__(self, tag="", interval=10.0, max_samples=2048, logger_=None):
        self.tag = tag
        self.interval = float(interval)
        self.max_samples = int(max_samples)
        self.log = logger_ or logger
        self._samples = OrderedDict()   # key -> deque[float]
        self._counters = OrderedDict()  # key -> int
        self._gauges = OrderedDict()    # key -> value
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._started_at = time.time()
        self._thread = None
        if self.interval > 0:
            self._thread = threading.Thread(
                target=self._run, name=f"perf-{tag or 'default'}", daemon=True
            )
            self._thread.start()

    # ---------------- 热路径接口（无 I/O） ----------------
    def add(self, key, value):
        with self._lock:
            samples = self._samples.get(key)
            if samples is None:
                samples = deque(maxlen=self.max_samples)
                self._samples[key] = samples
            samples.append(float(value))

    def count(self, key, n=1):
        with self._lock:
            self._counters[key] = self._counters.get(key, 0) + n

    def gauge(self, key, value):
        with self._lock:
            self._gauges[key] = value

    # ---------------- 汇总输出 ----------------
    def _run(self):
        while not self._stop.wait(self.interval):
            try:
                self.flush()
            except Exception as exc:      # 采样器绝不能把业务线程带崩
                self.log.warning("perf sampler flush 失败: %s", exc)

    def flush(self):
        with self._lock:
            samples, counters, gauges = self._samples, self._counters, self._gauges
            self._samples, self._counters, self._gauges = OrderedDict(), OrderedDict(), OrderedDict()

        elapsed = max(time.time() - self._started_at, 1e-6)
        self._started_at = time.time()

        parts = []
        if counters:
            for key, value in counters.items():
                if key in ("frames",):
                    parts.append(f"{key}={value}({value / elapsed:.1f}/s)")
                else:
                    parts.append(f"{key}={value}")
        if gauges:
            for key, value in gauges.items():
                parts.append(f"{key}={value}")
        for key, values in samples.items():
            if not values:
                continue
            ordered = sorted(values)
            n = len(ordered)
            p50 = ordered[n // 2]
            p95 = ordered[min(n - 1, int(n * 0.95))]
            parts.append(f"{key} p50={p50:.1f} p95={p95:.1f} max={ordered[-1]:.1f}")

        if not parts:
            return
        prefix = f"[perf] {self.tag} " if self.tag else "[perf] "
        self.log.debug("%s%.1fs | %s", prefix, elapsed, " | ".join(parts))

    def close(self):
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        try:
            self.flush()
        except Exception:
            pass
