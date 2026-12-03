"""
任务表（内存）。

算法服务不写任何数据库：每路任务的记录只活在这个字典里，
终态后再保留 JOB_RETENTION_S 秒供查询，之后由 janitor 线程删掉。
"""

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

TERMINAL_STATES = ("stopped", "failed")


def now_iso() -> str:
    """服务器本地时区、微秒精度，与接口文档 4.3 一致。"""
    return datetime.now().astimezone().isoformat(timespec='microseconds')


@dataclass
class JobRecord:
    job_id: str
    rtsp_url: str
    stream_key: str
    zoom_factor: int
    height_bias: float
    device_id: str
    enable_ocr: bool
    fps: int
    callback_url: Optional[str] = None
    publish_url: str = ""

    state: str = "starting"
    generation: Optional[str] = None
    measured_fps: Optional[float] = None
    last_frame_id: int = 0
    started_at: str = field(default_factory=now_iso)
    first_frame_at: Optional[str] = None
    worker_idx: Optional[int] = None
    ended_at: Optional[str] = None
    duration_s: Optional[float] = None
    fail_reason: Optional[str] = None
    _t0: float = field(default_factory=time.monotonic)

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    def elapsed_s(self) -> float:
        return round(time.monotonic() - self._t0, 3)

    # ---- 对外视图 ----
    def summary(self) -> Dict:
        return {
            'job_id': self.job_id,
            'state': self.state,
            'fps': self.measured_fps,
            'last_frame_id': self.last_frame_id,
            'worker_idx': self.worker_idx,
            'started_at': self.started_at,
        }

    def detail(self) -> Dict:
        return {
            'job_id': self.job_id,
            'state': self.state,
            'rtsp_url': self.rtsp_url,
            'stream_key': self.stream_key,
            'publish': {'stream_key': self.stream_key, 'rtsp_url': self.publish_url},
            'generation': self.generation,
            'fps': self.fps,
            'measured_fps': self.measured_fps,
            'last_frame_id': self.last_frame_id,
            'started_at': self.started_at,
            'first_frame_at': self.first_frame_at,
            'worker_idx': self.worker_idx,
            'zoom_factor': self.zoom_factor,
            'device_id': self.device_id,
        }

    def delete_view(self) -> Dict:
        duration = self.duration_s
        if duration is None and self.is_terminal:
            duration = self.elapsed_s()
        return {
            'job_id': self.job_id,
            'state': self.state,
            'duration_s': duration,
            'last_frame_id': self.last_frame_id,
        }

    def state_payload(self) -> Dict:
        """6.10 的 data 结构（WS 的 stream.state 与回调共用）。"""
        if self.state == 'running':
            data = {
                'state': 'running',
                'generation': self.generation,
                'publish': {'stream_key': self.stream_key, 'rtsp_url': self.publish_url},
                'first_frame_at': self.first_frame_at,
            }
            if self.fail_reason:
                data['reset'] = True
                data['reason'] = self.fail_reason
            return data
        if self.state == 'failed':
            return {'state': 'failed', 'reason': self.fail_reason or 'unknown',
                    'last_frame_id': self.last_frame_id}
        if self.state == 'stopped':
            return {'state': 'stopped',
                    'duration_s': self.duration_s if self.duration_s is not None else self.elapsed_s(),
                    'last_frame_id': self.last_frame_id}
        return {'state': self.state}


class JobRegistry:
    def __init__(self, retention_s: int = 600):
        self._lock = threading.Condition()
        self._jobs: Dict[str, JobRecord] = {}
        self.retention_s = max(0, int(retention_s))

    # ---- 增删查 ----
    def add(self, record: JobRecord) -> bool:
        """登记任务。已存在且未结束 → 返回 False（调用方回 409）。"""
        with self._lock:
            old = self._jobs.get(record.job_id)
            if old is not None and not old.is_terminal:
                return False
            self._jobs[record.job_id] = record
            return True

    def get(self, job_id: str) -> Optional[JobRecord]:
        with self._lock:
            return self._jobs.get(job_id)

    def remove(self, job_id: str):
        with self._lock:
            self._jobs.pop(job_id, None)

    def list(self) -> List[JobRecord]:
        with self._lock:
            return list(self._jobs.values())

    def active_count(self) -> int:
        with self._lock:
            return sum(1 for r in self._jobs.values() if not r.is_terminal)

    # ---- 更新 ----
    def update(self, job_id: str, **fields) -> Optional[JobRecord]:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            for k, v in fields.items():
                if v is not None or k in ('generation', 'first_frame_at', 'fail_reason'):
                    setattr(rec, k, v)
            self._lock.notify_all()
            return rec

    def set_state(self, job_id: str, state: str, **fields) -> Optional[JobRecord]:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            if rec.is_terminal and state not in TERMINAL_STATES:
                return rec          # 终态不再回退
            rec.state = state
            for k, v in fields.items():
                setattr(rec, k, v)
            if state in TERMINAL_STATES and rec.ended_at is None:
                rec.ended_at = now_iso()
                if rec.duration_s is None:
                    rec.duration_s = rec.elapsed_s()
            self._lock.notify_all()
            return rec

    def wait_terminal(self, job_id: str, timeout: float) -> Optional[JobRecord]:
        """等任务进入终态，最多 timeout 秒；超时返回当前记录。"""
        deadline = time.monotonic() + max(0.0, timeout)
        with self._lock:
            while True:
                rec = self._jobs.get(job_id)
                if rec is None or rec.is_terminal:
                    return rec
                remain = deadline - time.monotonic()
                if remain <= 0:
                    return rec
                self._lock.wait(remain)

    # ---- 保留期清理 ----
    def purge_expired(self):
        now = time.monotonic()
        with self._lock:
            for job_id, rec in list(self._jobs.items()):
                if rec.is_terminal and now - rec._t0 > self.retention_s:
                    self._jobs.pop(job_id, None)
