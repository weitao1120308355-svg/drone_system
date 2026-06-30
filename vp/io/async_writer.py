"""
异步视频写入器 - 后台线程写入视频文件，避免阻塞主流程
"""

import queue
import threading

import cv2

from vp.logging_config import setup_logger
logger = setup_logger()


class AsyncVideoWriter:
    def __init__(self, filename, fourcc, fps, frame_size, max_queue_size=30):
        self.filename = filename
        self.fourcc = fourcc
        self.fps = fps
        self.frame_size = frame_size
        self.queue = queue.Queue(maxsize=max_queue_size)
        self.running = True

        self.out = cv2.VideoWriter(filename, fourcc, fps, frame_size)

        self.thread = threading.Thread(target=self._write_worker, daemon=True)
        self.thread.start()

    def _write_worker(self):
        while self.running or not self.queue.empty():
            try:
                frame = self.queue.get(timeout=1.0)
                if frame is None:
                    break
                self.out.write(frame)
                self.queue.task_done()
            except queue.Empty:
                continue
            except Exception as e:
                print(f"视频写入错误: {e}")
                break

        while not self.queue.empty():
            try:
                frame = self.queue.get()
                if frame is not None:
                    self.out.write(frame)
            except queue.Empty:
                break

        self.out.release()
        logger.info("视频写入完成")

    def write_frame(self, frame):
        try:
            self.queue.put(frame)
            return True
        except queue.Full:
            try:
                self.queue.get()
                self.queue.put(frame)
                return True
            except Exception:
                return False
        except Exception:
            return False

    def stop(self):
        self.running = False
        self.thread.join(timeout=5.0)
