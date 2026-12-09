"""录像：流运行期间从 MediaMTX 拉 publish 流，落成 video_results/{video_id}.mp4。

算法服务不再录像（文档 8.8），由后端补。用 ffmpeg -c:v copy 直接转封装，
不重新编码，所以录像比实时画面滞后 1～2 秒、从关键帧开始，属正常现象。
"""

import os
import subprocess
import threading

from backend.adapters.logging import setup_logger

logger = setup_logger(__name__)

MAX_VIDEOS_IN_RESULTS = 50


def cleanup_video_results(local_save_dir, max_videos=MAX_VIDEOS_IN_RESULTS):
    """目录里 mp4 超过 max_videos 个时删最早的（逻辑照搬旧单体）。"""
    if not os.path.isdir(local_save_dir):
        return
    try:
        files = [f for f in os.listdir(local_save_dir) if f.lower().endswith('mp4')]
    except OSError as exc:
        logger.error('读取视频目录失败 %s: %s', local_save_dir, exc)
        return
    if len(files) <= max_videos:
        return

    paths = [os.path.join(local_save_dir, f) for f in files]
    try:
        paths.sort(key=os.path.getmtime)
    except OSError as exc:
        logger.error('获取视频保存时间失败: %s', exc)
        return

    for path in paths[:len(paths) - max_videos]:
        try:
            os.remove(path)
            logger.info('视频数量超过 %d 个，已删除最早保存的视频: %s', max_videos, path)
        except OSError as exc:
            logger.error('删除旧视频失败 %s: %s', path, exc)


class VideoRecorder:

    def __init__(self, rtsp_url, out_path, ffmpeg_bin=''):
        self.rtsp_url = rtsp_url
        self.out_path = out_path
        self.ffmpeg_bin = ffmpeg_bin or 'ffmpeg'
        self._proc = None
        self._lock = threading.Lock()

    def start(self):
        os.makedirs(os.path.dirname(self.out_path) or '.', exist_ok=True)
        cmd = [self.ffmpeg_bin, '-hide_banner', '-nostdin', '-loglevel', 'warning',
               '-rtsp_transport', 'tcp', '-i', self.rtsp_url,
               '-an', '-c:v', 'copy', '-y', self.out_path]
        try:
            self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as exc:
            logger.error('录像启动失败 %s: %s', self.out_path, exc)
            self._proc = None
            return
        logger.info('录像已启动 pid=%s → %s', self._proc.pid, self.out_path)

    def stop(self):
        """向 ffmpeg 的 stdin 写 q 让它正常收尾（这样 mp4 尾部索引才完整）。"""
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return None

        try:
            if proc.stdin is not None:
                proc.stdin.write(b'q')
                proc.stdin.flush()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            logger.warning('录像 5 秒内没退出，强制结束: %s', self.out_path)
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass

        if os.path.exists(self.out_path):
            logger.info('录像已保存 %s (%.1f MB)',
                        self.out_path, os.path.getsize(self.out_path) / 1024 / 1024)
            return self.out_path
        logger.warning('录像文件不存在（流可能没有真正建立）: %s', self.out_path)
        return None
