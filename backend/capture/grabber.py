"""抓图器：从 MediaMTX 拉 publish 流，维护环形缓冲，按 frame_id 取帧。

文档 8.3：事件发生在某一帧，但图像不在后端手里。抓图器负责回答
"frame_id = N 的那一帧长什么样"。

三个关键事实（来自 docs/算法服务接口.md 第 5 章与 7.2）：
- 算法按固定 fps 推流，第 N 帧的播放时刻是 output_pts_us = round(N * 1e6 / fps)；
- 同一路流可以被多个客户端同时拉，抓图器与录像器、浏览器 HLS 各拉各的；
- 中途接入的拉流客户端从最近的关键帧开始收，收到的第一帧不是流的第一帧。

所以 frame_id 有两条换算路径（文档 8.3）：
- pts_mode=True：frame_id = round(pts_us * fps / 1e6)      中途接入也准
- pts_mode=False：frame_id = L + k                         仅"流第一帧之前就接上"时准
启动后先用 20 帧做一次校准，决定用哪条。
"""

import os
import re
import subprocess
import threading
import time
from collections import deque

import numpy as np

from backend.adapters.logging import setup_logger

logger = setup_logger(__name__)

_PTS_RE = re.compile(r'pts_time:\s*(-?[\d.eE+]+)')


def ffmpeg_path(configured=''):
    return configured or 'ffmpeg'


def ffprobe_path(configured=''):
    """FFMPEG_BIN 指向 ffmpeg.exe 时，同目录下找 ffprobe。"""
    if not configured:
        return 'ffprobe'
    folder = os.path.dirname(configured)
    candidate = os.path.join(folder, 'ffprobe.exe') if os.name == 'nt' else os.path.join(folder, 'ffprobe')
    if os.path.exists(candidate):
        return candidate
    return 'ffprobe'


class FrameGrabber:

    def __init__(self, rtsp_url, fps=30, buffer_frames=60, start_timeout_s=10.0,
                 last_frame_id=None, name='', ffmpeg_bin=''):
        self.rtsp_url = rtsp_url
        self.fps = max(1, int(fps or 30))
        self.start_timeout_s = float(start_timeout_s)
        self.name = name or 'grabber'
        self.ffmpeg_bin = ffmpeg_bin or ''
        self._last_frame_id = last_frame_id or (lambda: 0)

        self.width = None
        self.height = None

        self._buffer = deque(maxlen=max(8, int(buffer_frames)))
        self._cond = threading.Condition()
        self._stop = threading.Event()
        self._proc = None
        self._thread = None

        # showinfo 解出的 pts（微秒），按到达顺序与帧一一配对
        self._pts = deque()
        self._pts_cond = threading.Condition()
        self._pts_available = True
        self._pts_miss = 0

        # 帧对齐校准
        self._frame_index = 0
        self._calib_base = None
        self._calib_samples = 0
        self._calib_ok = True
        self._calib_done = threading.Event()
        self.pts_mode = None

        self.frames_read = 0

    # ------------------------------------------------------------------ 对外
    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name='grabber-%s' % self.name,
                                        daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        with self._pts_cond:
            self._pts_cond.notify_all()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._thread is not None:
            self._thread.join(timeout=3)

    def clear(self):
        """清空缓冲（不改校准状态）。"""
        with self._cond:
            self._buffer.clear()
            self._cond.notify_all()
        with self._pts_cond:
            self._pts.clear()

    def reset(self):
        """reset 消息到达时调用：算法侧 ffmpeg 重启，帧号从 0 重新开始。

        缓冲要清、校准要重做，否则 pts_mode=False 时旧的高帧号会一直对不上新时间轴。
        """
        self.clear()
        self._frame_index = 0
        self._calib_base = None
        self._calib_samples = 0
        self._calib_ok = True
        self._calib_done.clear()
        self.pts_mode = None

    def wait_and_take(self, frame_ids, timeout_s=2.0):
        """等这些 frame_id 进缓冲（或超时 / 流结束）。

        返回的字典一定包含全部 frame_ids：等到的值是 ndarray，没等到的值是 None。
        """
        wanted = [int(fid) for fid in frame_ids]
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        taken = {}

        with self._cond:
            while True:
                taken = self._pick(wanted)

                # 全齐了
                if len(taken) == len(wanted):
                    break
                # 流停了，不会再有新帧
                if self._stop.is_set():
                    break
                # 超时
                remain = deadline - time.monotonic()
                if remain <= 0:
                    break
                # 睡一会再看，最长 0.2 秒醒一次
                self._cond.wait(min(remain, 0.2))

        # 缺的帧补 None，保证调用方拿到的键是齐的
        result = {}
        for fid in wanted:
            result[fid] = taken.get(fid)
        return result

    def _pick(self, wanted):
        """在缓冲里挑出 wanted 中的帧，返回 {frame_id: ndarray}；缺的不出现。"""
        picked = {}
        for fid, frame in self._buffer:
            if fid in wanted:
                picked[fid] = frame
        return picked

    # ------------------------------------------------------------------ 读流
    def _run(self):
        size = self._probe_size()
        if size is None:
            logger.error('[%s] %.1fs 内没等到流可读，抓图器不启动: %s',
                         self.name, self.start_timeout_s, self.rtsp_url)
            return
        self.width, self.height = size
        logger.info('[%s] 流可读: %dx%d %s', self.name, self.width, self.height, self.rtsp_url)

        while not self._stop.is_set():
            self._open_and_read()
            if self._stop.is_set():
                break
            time.sleep(1.0)

    def _probe_size(self):
        """ffprobe 查一次宽高；流还没出现时每 0.5 秒重试。"""
        cmd = [ffprobe_path(self.ffmpeg_bin), '-v', 'error', '-select_streams', 'v:0',
               '-show_entries', 'stream=width,height', '-of', 'csv=p=0', self.rtsp_url]
        deadline = time.monotonic() + self.start_timeout_s
        while not self._stop.is_set() and time.monotonic() < deadline:
            try:
                out = subprocess.run(cmd, capture_output=True, timeout=5)
                text = (out.stdout or b'').decode('utf-8', 'ignore').strip()
                if out.returncode == 0 and text:
                    parts = text.splitlines()[0].split(',')
                    if len(parts) >= 2:
                        return int(float(parts[0])), int(float(parts[1]))
            except Exception as exc:
                logger.debug('[%s] ffprobe 失败: %s', self.name, exc)
            time.sleep(0.5)
        return None

    def _open_and_read(self):
        """起 ffmpeg 子进程，按固定帧大小读裸帧，直到管道断开。"""
        cmd = [ffmpeg_path(self.ffmpeg_bin), '-hide_banner', '-nostdin', '-loglevel', 'info',
               '-rtsp_transport', 'tcp', '-i', self.rtsp_url,
               '-an', '-vf', 'showinfo', '-f', 'rawvideo', '-pix_fmt', 'bgr24', '-']
        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, bufsize=10 ** 7)
        except Exception as exc:
            logger.error('[%s] 启动 ffmpeg 失败: %s', self.name, exc)
            return

        stderr_thread = threading.Thread(target=self._drain_stderr, args=(self._proc,),
                                         name='grabber-stderr-%s' % self.name, daemon=True)
        stderr_thread.start()

        framesize = self.width * self.height * 3
        stdout = self._proc.stdout
        logger.info('[%s] ffmpeg 已启动 pid=%s 帧大小=%d 字节', self.name, self._proc.pid, framesize)

        while not self._stop.is_set():
            try:
                buf = stdout.read(framesize)
            except Exception as exc:
                logger.warning('[%s] 读取管道失败: %s', self.name, exc)
                break
            if not buf or len(buf) < framesize:
                break
            frame = np.frombuffer(buf, dtype=np.uint8).reshape((self.height, self.width, 3))
            self._classify(frame)

        try:
            self._proc.terminate()
        except Exception:
            pass
        if not self._stop.is_set():
            logger.warning('[%s] ffmpeg 退出，准备重连', self.name)

    def _drain_stderr(self, proc):
        """解析 showinfo 输出的 pts_time，供帧对齐用。"""
        try:
            for line in proc.stderr:
                text = line.decode('utf-8', 'ignore')
                match = _PTS_RE.search(text)
                if not match:
                    continue
                try:
                    pts_us = int(round(float(match.group(1)) * 1_000_000))
                except ValueError:
                    continue
                with self._pts_cond:
                    self._pts.append(pts_us)
                    self._pts_cond.notify_all()
        except Exception:
            pass

    def _take_pts(self, timeout_s=0.2):
        if not self._pts_available:
            return None
        deadline = time.monotonic() + timeout_s
        with self._pts_cond:
            while not self._pts:
                if self._stop.is_set():
                    return None
                remain = deadline - time.monotonic()
                if remain <= 0:
                    self._pts_miss += 1
                    if self._pts_miss >= 10:
                        self._pts_available = False
                        logger.warning('[%s] 连续 %d 帧拿不到 pts，改用帧计数对齐',
                                       self.name, self._pts_miss)
                    return None
                self._pts_cond.wait(min(remain, 0.05))
            self._pts_miss = 0
            return self._pts.popleft()

    # ------------------------------------------------------------------ 帧对齐
    def _classify(self, frame):
        index = self._frame_index
        self._frame_index += 1
        self.frames_read += 1

        if self._calib_base is None:
            # 校准起点 L：抓图器收到第一帧时，后端已收到的最大 frame_id
            self._calib_base = int(self._last_frame_id() or 0)
            logger.info('[%s] 抓图器接上，L=%d', self.name, self._calib_base)

        pts_us = self._take_pts()
        if not self._calib_done.is_set():
            self._calibrate(pts_us, index)

        if self.pts_mode is False or pts_us is None:
            frame_id = self._calib_base + index
        else:
            frame_id = int(round(pts_us * self.fps / 1_000_000))

        with self._cond:
            self._buffer.append((frame_id, frame))
            self._cond.notify_all()

    def _calibrate(self, pts_us, index):
        """前 20 帧比对 pts 与 (L+k)/fps；全对上才启用 pts_mode。"""
        if pts_us is None:
            if index + 1 >= 20:
                self.pts_mode = False
                self._calib_done.set()
                with self._cond:
                    self._buffer.clear()
                    self._cond.notify_all()
                logger.warning('[%s] 无 pts 可比对，校准结果 pts_mode=False (L=%d)',
                               self.name, self._calib_base)
            return

        expected = (self._calib_base + index) * 1_000_000 / self.fps
        if abs(pts_us - expected) > 1000:
            self._calib_ok = False
        self._calib_samples += 1
        if self._calib_samples >= 20:
            self.pts_mode = self._calib_ok
            self._calib_done.set()
            logger.info('[%s] 帧对齐校准完成: L=%d pts_mode=%s',
                        self.name, self._calib_base, self.pts_mode)
            if not self.pts_mode:
                # 校准期间按 pts 标注；改回帧计数后这些标注作废，清空缓冲重新开始
                with self._cond:
                    self._buffer.clear()
                    self._cond.notify_all()
                if self._calib_base > 2:
                    logger.warning('[%s] 帧对齐不可靠，截图可能偏移若干帧', self.name)
