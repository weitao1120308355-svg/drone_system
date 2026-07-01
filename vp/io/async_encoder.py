"""
异步帧编码/发送器 - 后台线程编码 JPEG 并通过 Socket.IO 发送给客户端
"""

import queue
import threading
import time
import cv2
from vp.logging_config import setup_logger
logger = setup_logger()


class AsyncFrameEncoder:
    def __init__(self, client_id, stream_service, max_queue_size=30, mode='MP4', fps=30):
        self.client_id = client_id
        self.stream_service = stream_service  # 持有引用，emit 时延迟获取 socketio
        self.queue = queue.Queue(maxsize=max_queue_size)
        self.running = True
        self.mode = mode
        self.interval = 1 / fps

        self.thread = threading.Thread(target=self._encoder_worker, daemon=True)
        self.thread.start()

    def _encoder_worker(self):

        last_update_time = time.time()
        loop_times = 0
        fps_sum = 0

        while self.running or not self.queue.empty():
            try:
                start_time = time.time()
                (speed, avg_speed, processed_frame, items_info) = self.queue.get(timeout=1.0)
                self.queue.task_done()

                buffer_start = time.time()
                _, buffer = cv2.imencode('.jpg', processed_frame, [
                    cv2.IMWRITE_JPEG_QUALITY, 75
                ])
                buffer_dur = (time.time() - buffer_start) * 1e3

                cur_fps = 1 / ((time.time() + 0.0001) - last_update_time)
                fps_sum += cur_fps
                loop_times += 1
                cur_time = str(time.time())

                # 延迟获取 socketio（避免初始化时为 None）
                socketio = getattr(self.stream_service, '_socketio', None)
                if socketio is not None:
                    socketio.emit('new_frame', {
                        'client_id': self.client_id,
                        'frame': buffer.tobytes(),
                        'fps': cur_fps,
                        'Speed': speed,
                        'avgSpeed': avg_speed,
                        'cur_time': cur_time,
                        'items_info': items_info,
                    }, room=self.client_id)
                else:
                    logger.warning("socketio 未就绪，帧未发送")

                logger.debug("buffer encoding: %.2f ms, fps: %.2f", buffer_dur, cur_fps)
                last_update_time = time.time()

                elapsed = time.time() - start_time
                sleep_time = max(0, self.interval - elapsed)

                if self.mode == 'rtsp':
                    time.sleep(sleep_time)

            except queue.Empty:
                continue
            except Exception as e:
                logger.error("视频编码/发送线程错误: %s", e)
                break

        logger.info("视频编码/发送平均FPS: %.2f", fps_sum / loop_times if loop_times else 0)

    def send_process(self, speed, avg_speed, processed_frame, items_info):
        item = (speed, avg_speed, processed_frame, items_info)
        try:
            self.queue.put_nowait(item)
            return True
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(item)
                return True
            except queue.Full:
                return False
        except Exception:
            return False

    def stop(self):
        self.running = False
        self.thread.join(timeout=1.0)
