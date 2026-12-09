"""单路流的全部状态（文档 8.1）。

一个 StreamJob 对应一个浏览器连接的一次起流，持有：
- 起流参数与算法服务侧标识（job_id / stream_key / generation）
- 事件判定器、抓图器、录像器
- 帧消费管道：WS 线程只负责入队，映射/转发/判定在这个线程里做，
  截图等待放到线程池，保证 new_frame 不会被 2 秒的取图等待拖住。
"""

import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from backend.core.logging import setup_logger

from backend.events.judge import EventJudge
from backend.events.store import LineCache, build_txt_line

logger = setup_logger(__name__)

FRAME_QUEUE_SIZE = 240        # 约 8 秒；满了丢最旧的帧，优先保证低延迟
CAPTURE_INTERVAL = 5          # 触发帧之后每隔 5 帧取一张
CAPTURE_COUNT = 4
CAPTURE_TIMEOUT_S = 2.0


def _num_str(value):
    """像素值转字符串：整数就不带小数点，和旧 items_info 的观感一致。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return '0'
    if abs(number - round(number)) < 1e-6:
        return str(int(round(number)))
    return str(round(number, 2))


def map_items(items):
    """frame v1 的 items[] → 旧 items_info[]（文档 8.2 表 A）。

    box 为 null 的目标直接跳过：没有框就算不出中心点，事件判定也用不上（文档 13）。
    """
    mapped = []
    for item in items or []:
        box = item.get('box')
        if not box or len(box) < 4:
            continue
        try:
            x, y, w, h = (float(box[0]), float(box[1]), float(box[2]), float(box[3]))
        except (TypeError, ValueError):
            continue
        mapped.append({
            'id': str(item.get('track_id')),
            'class_name': item.get('class_name'),
            'conf': item.get('conf'),
            'p_location_xy': [_num_str(x + w / 2), _num_str(y + h / 2)],
            'p_w': _num_str(w),
            'p_h': _num_str(h),
            'p_size': _num_str(w * h),
            'velocity': item.get('velocity'),
            'plate': item.get('plate'),
            'Pose': item.get('pose'),
            'geo': item.get('geo'),
            'loc': item.get('loc'),
        })
    return mapped


class StreamJob:

    def __init__(self, settings, socketio, client_id, job_id, video_id, rtsp_url,
                 task_name, device_id, zoom_factor, height_bias, started_at, started_at_str):
        self.settings = settings
        self._socketio = socketio

        self.client_id = client_id
        self.job_id = job_id
        self.stream_key = job_id
        self.video_id = video_id

        self.rtsp_url = rtsp_url
        self.task_name = task_name
        self.device_id = device_id
        self.zoom_factor = zoom_factor
        self.height_bias = height_bias

        self.started_at = started_at            # naive 本地时间，用于 /api/inspections 的 active
        self.started_at_str = started_at_str    # stream_started / drone_position 共用
        self.start_time = time.time()

        self.state = 'starting'
        self.generation = None
        self.publish_rtsp_url = ''
        self.hls_url = ''
        self.prepared_generation = None

        self.stop_requested = False
        self.finalized = False
        self.silent = False                     # 浏览器断开后不再发任何 Socket 事件
        self.finished = threading.Event()       # 终态处理完成（起流前清理旧流时要等它）

        self.drone_info = {
            'horizontalSpeed': 3,
            'pitchAngle': -21,
            'gPitch': -45,
            'relativeAltitude': 50,
        }
        self.last_position_sent = float('-inf')
        self.lock = threading.RLock()

        self.last_frame_id = 0
        self.judge = EventJudge(client_id, enable=settings.llm_enable)
        self.grabber = None
        self.recorder = None
        self.store = None

        self._lines = LineCache()
        self._frames = queue.Queue(maxsize=FRAME_QUEUE_SIZE)
        self._pipeline = None
        self._running = threading.Event()
        self._executor = ThreadPoolExecutor(max_workers=CAPTURE_COUNT,
                                            thread_name_prefix='capture-%s' % client_id)
        self._captures = set()
        self._capture_lock = threading.Lock()

    # ------------------------------------------------------------------ 帧管道
    def start_pipeline(self):
        if self._pipeline is not None:
            return
        self._running.set()
        self._pipeline = threading.Thread(target=self._drain, name='frames-%s' % self.client_id,
                                          daemon=True)
        self._pipeline.start()

    def stop_pipeline(self, timeout=3.0):
        self._running.clear()
        try:
            self._frames.put_nowait(None)
        except queue.Full:
            pass
        if self._pipeline is not None:
            self._pipeline.join(timeout=timeout)

    def on_frame(self, message):
        """WS 线程调用：只入队，绝不阻塞（慢一帧就丢最旧的）。"""
        try:
            self._frames.put_nowait(message)
        except queue.Full:
            try:
                self._frames.get_nowait()
                self._frames.put_nowait(message)
            except (queue.Empty, queue.Full):
                pass

    def on_reset(self, message):
        """算法侧 ffmpeg 重启：帧号归零，判定状态与抓图缓冲都要清（文档 7.2）。"""
        with self.lock:
            self.generation = message.get('generation') or self.generation
            self.prepared_generation = None
            # 新时间轴从 0 开始：抓图器的校准起点 L 也要跟着归零
            self.last_frame_id = 0
        self.judge.reset()
        self._lines = LineCache()
        if self.grabber is not None:
            self.grabber.reset()

    # ------------------------------------------------------------------ 管道主体
    def _drain(self):
        while self._running.is_set() or not self._frames.empty():
            try:
                message = self._frames.get(timeout=0.5)
            except queue.Empty:
                continue
            if message is None:
                break
            try:
                self._handle_frame(message)
            except Exception as exc:
                logger.exception('[%s] 处理帧失败: %s', self.client_id, exc)
        logger.info('[%s] 帧管道已退出', self.client_id)

    def _handle_frame(self, message):
        frame_id = message.get('frame_id')
        if frame_id is None:
            return
        frame_id = int(frame_id)
        if frame_id > self.last_frame_id:
            self.last_frame_id = frame_id

        items = map_items(message.get('items'))
        payload = self._new_frame_payload(message, frame_id, items)
        if not self.silent and self._socketio is not None:
            try:
                self._socketio.emit('new_frame', payload, room=self.client_id)
            except Exception as exc:
                logger.debug('[emit] new_frame 推送失败: %s', exc)

        if not self.judge.enable:
            return

        self._lines.put(frame_id, build_txt_line(items))
        if self.grabber is not None and self.grabber.width:
            self.judge.set_frame_size(self.grabber.width, self.grabber.height)
        for hit in self.judge.feed(frame_id, items):
            self._dispatch_capture(hit)

    def _new_frame_payload(self, message, frame_id, items):
        """文档 6.2 的 new_frame：键名与旧版一致，值从 frame v1 映射。"""
        measured_fps = message.get('measured_fps')
        return {
            'frame': b'',                       # 前端 live.js 不读这个字段（已核实）
            'client_id': self.client_id,
            'frame_seq': frame_id,
            'frame_pts_us': message.get('output_pts_us'),
            'fps': float(measured_fps) if measured_fps is not None else 0.0,
            'Speed': message.get('speed'),
            'avgSpeed': message.get('avg_speed'),
            'cur_time': str(time.time()),
            'items_info': items,
            'device_id': self.device_id,
            'job_id': self.job_id,
            'stream_id': 'live/%s/%s' % (self.job_id, self.device_id),
            'stream_generation': self.generation,
            'output_pts_us': message.get('output_pts_us'),
            'event_id': '%s-frame-%s' % (self.generation, frame_id),
        }

    # ------------------------------------------------------------------ 截图
    def _dispatch_capture(self, hit):
        frame_ids = [hit.frame_id + CAPTURE_INTERVAL * i for i in range(CAPTURE_COUNT)]
        future = self._executor.submit(self._capture, hit, frame_ids)
        with self._capture_lock:
            self._captures.add(future)
        future.add_done_callback(self._forget_capture)

    def _forget_capture(self, future):
        with self._capture_lock:
            self._captures.discard(future)
        try:
            future.result()
        except Exception as exc:
            logger.error('截图任务失败: %s', exc)

    def _capture(self, hit, frame_ids):
        grabber = self.grabber
        if grabber is None:
            logger.warning('[%s] 抓图器未就绪，事件丢弃 %s', self.client_id, hit.event_name)
            return
        taken = grabber.wait_and_take(frame_ids, timeout_s=CAPTURE_TIMEOUT_S)

        # 只留真正取到的帧：超时的那些值是 None
        captured = []
        for frame_id, image in taken.items():
            if image is not None:
                captured.append((frame_id, image))
        captured.sort(key=lambda pair: pair[0])

        got = []
        for frame_id, _image in captured:
            got.append(frame_id)
        logger.info('[%s] 事件 %s 触发帧=%d 取到帧号=%s',
                    self.client_id, hit.event_name, hit.frame_id, got)

        trigger_line = self._lines.get(hit.frame_id)

        def line_for(frame_id):
            return self._lines.get(frame_id, trigger_line)

        if self.store is not None:
            self.store.save(hit, captured, line_for)

    def flush_events(self, timeout=6.0):
        """流结束时把还没凑满 4 张的事件收尾（文档 7.4 第 2 步）。"""
        deadline = time.monotonic() + timeout
        with self._capture_lock:
            pending = list(self._captures)
        for future in pending:
            remain = deadline - time.monotonic()
            if remain <= 0:
                break
            try:
                future.result(timeout=remain)
            except Exception:
                pass
        logger.info('[%s] 截图收尾完成，未完成事件 %d 个',
                    self.client_id, sum(1 for f in pending if not f.done()))

    # ------------------------------------------------------------------ 清理
    def stop_children(self):
        """停抓图器与录像器（终态处理第 1 步）。"""
        if self.grabber is not None:
            self.grabber.stop()
        if self.recorder is not None:
            self.recorder.stop()
            self._maybe_transfer()

    def _maybe_transfer(self):
        if not self.settings.video_transfer_enable:
            logger.info('视频传输已禁用: BE_VIDEO_TRANSFER_ENABLE=false')
            return
        video_id = self.video_id
        video_dir = self.settings.video_dir
        thread = threading.Thread(target=self._upload, args=(video_id, video_dir),
                                  name='upload-%s' % video_id, daemon=True)
        thread.start()

    @staticmethod
    def _upload(video_id, video_dir):
        try:
            from backend.core.trans_video import trans_video

            trans_video(video_id, local_save_dir=video_dir)
            logger.info('视频传输完成 %s', video_id)
        except Exception as exc:
            logger.error('视频传输失败 %s: %s', video_id, exc)

    def close(self):
        self._executor.shutdown(wait=False)
