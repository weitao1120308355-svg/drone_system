"""
异步帧编码/发送器 - 后台线程编码, 将图片编码为H264,发送给流媒体服务器

输出通道统一走 sink（见 vp/streaming/sink.py）：
  - 旧单体：LegacySocketSink，按改造前的 new_frame / stream_prepared 结构发 Socket.IO
  - 算法服务：WorkerQueueSink，把 frame / reset / state 消息放进 mp.Queue
推流帧序号 frame_seq 只在成功写入 ffmpeg stdin 之后 +1，所以输出帧与 frame_id 严格一一对应。
"""
import subprocess
import queue
import threading
import time
from collections import deque
from datetime import datetime
from urllib.parse import urlparse, urlunparse
from urllib.request import urlopen
import cv2
import os
from vp.logging_config import setup_logger
from vp.streaming.frame_message import build_frame_message, build_reset_message
logger = setup_logger()

DEFAULT_FFMPEG_BIN = r'D:\ffmpeg\ffmpeg-n6.1.3-win64-gpl-6.1\bin\ffmpeg.exe'
DEFAULT_RTSP_BASE = 'rtsp://192.168.1.220:8554/live'

_ffmpeg_path_warned = False


def _env_int(name, default):
    raw = os.getenv(name)
    if raw is None or not str(raw).strip():
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning("环境变量 %s=%r 不是整数, 使用默认值 %s", name, raw, default)
        return int(default)


def _now_iso():
    """服务器本地时区、微秒精度，例如 2026-12-03T14:03:12.503121+08:00。"""
    return datetime.now().astimezone().isoformat(timespec='microseconds')


class AsyncStreamEncoder:
    def __init__(self, client_id, stream_service, max_queue_size=30, mode='MP4', fps=30,
                 rtsp_base_url=None, device_id="001", job_id=None, stream_key=None):
        self.client_id = client_id
        self.device_id = device_id
        self.job_id = job_id if job_id is not None else "None"  # 测试服务器对接：启动请求的 jobId
        self.stream_service = stream_service  # 持有引用,输出通道延迟获取
        self.queue = queue.Queue(maxsize=max_queue_size)
        self.running = True
        self.mode = mode
        self.fps = max(1, int(fps or 30))   # 编码帧率,必须与 ffmpeg -r 一致

        # 推流地址 = {基地址}/{stream_key}；旧单体不传 stream_key 时保持 live/{client_id}/{device_id}
        base = (rtsp_base_url
                or os.getenv('RTSP_PUSH_BASE')
                or os.getenv('MEDIAMTX_RTSP')
                or DEFAULT_RTSP_BASE).rstrip('/')
        self.stream_key = stream_key or f"{client_id}/{device_id}"
        self.rtsp_base_url = base
        self.rtsp_url = f"{base}/{self.stream_key}"

        # 旧单体前端要播 HLS，算法服务不用（这里只是算出来放着，不参与判断）
        self.hls_url = self.rtsp_to_hls(self.rtsp_url, hls_port=8888)

        # 流会话唯一标识：每次建流生成一个,重新建流或时间轴重置时更换
        self.stream_generation = self._new_generation()
        self.stream_id = f"live/{self.client_id}/{self.device_id}"
        self.prepared_generation = None

        # ffmpeg 相关配置（全部可从环境变量改，不再写死）
        self.ffmpeg_bin = os.getenv('FFMPEG_BIN') or DEFAULT_FFMPEG_BIN
        if not os.getenv('FFMPEG_BIN'):
            global _ffmpeg_path_warned
            if not _ffmpeg_path_warned:
                _ffmpeg_path_warned = True
                logger.warning("FFMPEG_BIN 未配置, 回退到内置路径: %s", DEFAULT_FFMPEG_BIN)
        self.video_encoder = os.getenv('VIDEO_ENCODER', 'h264_nvenc').strip() or 'h264_nvenc'
        self.max_restarts = _env_int('FFMPEG_MAX_RESTARTS', 3)
        self.restarts = 0
        self.fatal_reason = None
        self._first_frame_done = False        # 首帧是否写过（区分首次 running 与重启后的 running）
        self._last_restart_reason = None

        # FFmpeg子进程相关,首帧到达后才真正启动（需要知道宽高）
        self.ffmpeg_proc = None
        self._ffmpeg_tail = deque(maxlen=20)   # ffmpeg 最后几行输出，推流失败时一起打出来
        self._ffmpeg_log_file = None
        self._ffmpeg_log_started = False
        self.frame_width = None
        self.frame_height = None
        self.frame_seq = 0  # 单调递增序号,只在真正写入ffmpeg成功后才+1,供后端做帧级对齐
        # 该任务已输出过的 track_id，用于区分 new / tracked
        self.seen_tracks = set()

        # 事件送图：**默认不节流** —— 只要命中类别就每帧发图,与改造前完全一致。
        # 仅 LegacySocketSink 需要图片；算法服务不走这条路径。
        try:
            self.img_send_interval = float(os.getenv('VP_IMG_SEND_MIN_INTERVAL', 0) or 0)
        except (TypeError, ValueError):
            logger.warning("VP_IMG_SEND_MIN_INTERVAL 不是数字, 按 0(不节流) 处理")
            self.img_send_interval = 0.0
        self.img_send_enable = os.getenv('VP_IMG_SEND_ENABLE', 'true').strip().lower() not in {
            '0', 'false', 'no', 'off', 'disable', 'disabled'
        }
        self._img_last_sent = {}
        self.classes_to_send = ['muck', 'trash', 'garbage truck', 'watering truck',
                                'cleaner', 'Road cracks', 'Road Marking Anomaly']
        # 编码队列积压导致丢帧时,做计数 + 限流告警（原先完全静默）
        self.dropped_frames = 0
        self._last_drop_warn = 0.0
        self._no_sink_warned = False
        # 最近 5 秒的写出时刻，用来算 measured_fps（瞬时值在丢帧抖动时会跳到几百，没有参考价值）
        self._fps_marks = deque(maxlen=2000)
        self._fps_start = time.time()

        self.thread = threading.Thread(target=self._encoder_worker, daemon=True)
        self.thread.start()

    # ------------------------------------------------------------------ sink
    def _get_sink(self):
        """取注入的输出通道。取不到返回 None（旧单体由 service 注入 LegacySocketSink）。"""
        return getattr(self.stream_service, 'sink', None)

    @staticmethod
    def _new_generation():
        """生成一次流会话的唯一标识；重新建流时换新,帧序号从 0 重新开始"""
        return "session-" + str(int(time.time() * 1000))

    # ------------------------------------------------------------------ ffmpeg
    def _start_ffmpeg(self, width, height):
        """启动FFmpeg子进程,硬件编码H.264并推流到流媒体服务器"""
        # 本地压测/无流媒体服务器时用 VP_STREAM_SINK=null：照常编码但不推流
        null_sink = os.getenv('VP_STREAM_SINK', '').strip().lower() == 'null'
        cmd = [
            self.ffmpeg_bin,
            '-y',
            '-f', 'rawvideo',
            '-pix_fmt', 'bgr24',
            '-s', f'{width}x{height}',
            '-r', str(self.fps),
            '-i', '-',
            '-c:v', self.video_encoder,
            '-preset', 'p4',
            '-tune', 'll',
            '-b:v', '2M',
            '-g', str(self.fps * 2),
            '-pix_fmt', 'yuv420p',
        ]
        if null_sink:
            cmd += ['-f', 'null', '-']
        else:
            cmd += ['-f', 'rtsp', '-rtsp_transport', 'tcp', self.rtsp_url]
        logger.debug("[ffmpeg] 启动命令: %s", " ".join(cmd))
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=self._open_ffmpeg_log(),
        )
        if proc.stderr is not None:
            # 没有落到文件时（日志文件打不开）靠 PIPE 消费，避免缓冲区写满卡死 ffmpeg
            threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
        logger.info("FFmpeg推流已启动: %s (%dx%d)", self.rtsp_url, width, height)
        return proc

    def _open_ffmpeg_log(self):
        """ffmpeg 的 stderr 落到 logs/ffmpeg-<client>.log：推流失败时能直接看到编码器报错。

        首次写文件（截断），同一任务内 ffmpeg 重启时追加，保留重启前的报错。
        打不开文件就退回 PIPE，由 _drain_stderr 消费（不阻塞、也不留日志）。
        """
        try:
            log_dir = os.path.join(os.getcwd(), 'logs')
            os.makedirs(log_dir, exist_ok=True)
            path = os.path.join(log_dir, f'ffmpeg-{self.client_id}.log')
            mode = 'ab' if self._ffmpeg_log_started else 'wb'
            handle = open(path, mode)
            self._ffmpeg_log_started = True
            self._ffmpeg_log_file = handle
            return handle
        except Exception:
            self._ffmpeg_log_file = None
            return subprocess.PIPE

    def _wait_hls_readable(self, timeout_total=5.0, interval=0.2):
        """对接要求2：HLS 播放列表已可读取时才发 stream_prepared。仅旧单体用。"""
        if os.getenv('VP_STREAM_SINK', '').strip().lower() == 'null':
            return True   # 本地压测不推流,也就没有 HLS 可等
        deadline = time.time() + timeout_total
        while time.time() < deadline:
            try:
                with urlopen(self.hls_url, timeout=1.0) as resp:
                    if resp.status == 200:
                        return True
            except Exception:
                pass
            time.sleep(interval)
        return False

    def _drain_stderr(self, proc):
        try:
            for line in proc.stderr:
                text = line.decode(errors='ignore').rstrip()
                self._ffmpeg_tail.append(text)
                logger.debug("[ffmpeg:%s] %s", self.client_id, text)
        except Exception:
            pass

    def _close_ffmpeg_log(self):
        if self._ffmpeg_log_file is not None:
            try:
                self._ffmpeg_log_file.close()
            except Exception:
                pass
            self._ffmpeg_log_file = None

    def _restart_ffmpeg(self, reason='ffmpeg_restart'):
        """重启 ffmpeg：时间轴归零、换 generation，并在新帧之前发 reset。

        返回 False 表示已超过重启上限（任务应终止）。
        """
        if self.ffmpeg_proc is not None:
            try:
                self.ffmpeg_proc.kill()
            except Exception:
                pass
            self.ffmpeg_proc = None
        self._close_ffmpeg_log()

        self.restarts += 1
        if self.restarts > self.max_restarts:
            logger.error("ffmpeg 第 %d 次重启, 超过上限 %d, 任务终止 (job_id=%s)",
                         self.restarts, self.max_restarts, self.job_id)
            self.fatal_reason = 'ffmpeg_restart_limit'
            self._notify_state('failed', {'reason': self.fatal_reason,
                                          'last_frame_id': self.frame_seq - 1})
            self.running = False
            return False

        self.frame_seq = 0  # FFmpeg重启后编码器PTS会归零,序号需要同步重置
        self.stream_generation = self._new_generation()
        self.prepared_generation = None
        self._last_restart_reason = reason

        sink = self._get_sink()
        if sink is not None and not sink.wants_legacy_payload:
            # 算法服务：明确告诉调用方时间轴换了。旧单体靠 new_frame 里的 generation 自行识别。
            sink.on_reset(self.client_id, build_reset_message(
                job_id=self.job_id,
                generation=self.stream_generation,
                reason=reason,
            ))
            logger.warning("流会话重置: job_id=%s generation=%s reason=%s",
                           self.job_id, self.stream_generation, reason)

        self.ffmpeg_proc = self._start_ffmpeg(self.frame_width, self.frame_height)
        return True

    # ------------------------------------------------------------------ 状态 / 载荷
    def _publish_info(self):
        return {'stream_key': self.stream_key, 'rtsp_url': self.rtsp_url}

    def _legacy_prepared_payload(self):
        return {
            'client_id': self.client_id,
            'hls_url': self.hls_url,
            'rtsp_url': self.rtsp_url,
            'device_id': self.device_id,
            'job_id': self.job_id,
            'stream_id': self.stream_id,
            'stream_generation': self.stream_generation,
        }

    def _notify_state(self, state, extra):
        """把状态变化交给 sink。extra 里同时放新结构字段与旧单体需要的载荷。"""
        sink = self._get_sink()
        if sink is None:
            return
        detail = {
            'state': state,
            'client_id': self.client_id,
            'job_id': self.job_id,
            'generation': self.stream_generation,
            'publish': self._publish_info(),
        }
        detail.update(extra or {})
        detail.setdefault('legacy_event', 'stream_prepared' if state == 'running' else None)
        # 第一个参数是分发键：旧单体按 socket 房间（client_id）投递，算法服务里 client_id 就是 job_id
        sink.on_state(self.client_id, state, detail)

    def _on_first_frame(self):
        """首帧写入 ffmpeg 成功：发 running 状态（旧单体即 stream_prepared）。"""
        sink = self._get_sink()
        first_at = _now_iso()
        if sink is not None and sink.wants_hls_wait:
            # 对接要求2：只有 HLS 已可读取时才发；等待失败则降级照发并告警
            if self._wait_hls_readable():
                logger.debug("HLS 已可读, 发送 stream_prepared, %s", self.hls_url)
            else:
                logger.error("HLS 播放列表 5s 内仍不可读, 降级发送 stream_prepared: %s", self.hls_url)

        self._notify_state('running', {
            'first_frame_at': first_at,
            'reset': self._first_frame_done,
            'reason': self._last_restart_reason if self._first_frame_done else None,
            'legacy_event': 'stream_prepared',
            'legacy_payload': self._legacy_prepared_payload(),
        })
        logger.info("首帧已写出, 任务进入 running: job_id=%s generation=%s rtsp=%s%s",
                    self.job_id, self.stream_generation, self.rtsp_url,
                    f" (重启后, reason={self._last_restart_reason})" if self._first_frame_done else "")
        self.prepared_generation = self.stream_generation
        self._first_frame_done = True

    def _legacy_frame_payload(self, current_seq, cur_fps, speed, avg_speed, cur_time,
                              items_info, processed_frame):
        """旧 new_frame 的完整载荷（含 JPEG）。只有 LegacySocketSink 需要。"""
        frame_bytes = b''
        send_img_flag = self.send_img(items_info)
        if send_img_flag:
            ok, buffer = cv2.imencode('.jpg', processed_frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
            if ok:
                frame_bytes = buffer.tobytes()
            else:
                logger.warning("事件帧JPEG编码失败, client_id=%s, seq=%d", self.client_id, current_seq)

        return {
            'frame': frame_bytes if send_img_flag else b'',
            'client_id': self.client_id,
            'frame_seq': current_seq,
            'frame_pts_us': current_seq / self.fps * 1e6,
            'fps': cur_fps,
            'Speed': speed,
            'avgSpeed': avg_speed,
            'cur_time': cur_time,
            'items_info': items_info,
            'device_id': self.device_id,
            'job_id': self.job_id,
            'stream_id': self.stream_id,
            'stream_generation': self.stream_generation,
            'output_pts_us': int(current_seq * 1000000 / self.fps),
            'event_id': f"{self.stream_generation}-frame-{current_seq}",
        }

    # ------------------------------------------------------------------ 主循环
    def _measured_fps(self):
        """最近 5 秒的写出帧率。窗口刚起步时按已过时间算，避免前几帧显示成 0。"""
        now = time.time()
        self._fps_marks.append(now)
        while self._fps_marks and now - self._fps_marks[0] > 5.0:
            self._fps_marks.popleft()
        span = min(5.0, max(0.5, now - self._fps_start))
        return len(self._fps_marks) / span

    def _encoder_worker(self):

        last_update_time = time.time()
        loop_times = 0
        fps_sum = 0

        while self.running or not self.queue.empty():
            try:

                (speed, avg_speed, processed_frame, items_info) = self.queue.get(timeout=1.0)
                self.queue.task_done()

                h, w = processed_frame.shape[:2]

                # 首帧到达时才启动FFmpeg（此时才知道实际分辨率）
                if self.ffmpeg_proc is None:
                    self.frame_width, self.frame_height = w, h
                    self.ffmpeg_proc = self._start_ffmpeg(w, h)

                elif (w, h) != (self.frame_width, self.frame_height):
                    # 分辨率变化（例如变焦切换导致输出尺寸改变）,需要重启编码器
                    logger.warning("检测到分辨率变化 %dx%d -> %dx%d,重启FFmpeg",
                                   self.frame_width, self.frame_height, w, h)
                    self.frame_width, self.frame_height = w, h
                    if not self._restart_ffmpeg('resolution_change'):
                        break

                buffer_start = time.time()
                try:
                    self.ffmpeg_proc.stdin.write(processed_frame.tobytes())
                except (BrokenPipeError, OSError) as e:
                    logger.error("FFmpeg管道写入失败,尝试重启: %s (退出码=%s, 末尾输出=%s)",
                                 e, self.ffmpeg_proc.poll() if self.ffmpeg_proc else None,
                                 " | ".join(self._ffmpeg_tail))
                    if not self._restart_ffmpeg('ffmpeg_restart'):
                        break
                    continue
                buffer_dur = (time.time() - buffer_start) * 1e3

                if self.prepared_generation != self.stream_generation:
                    # 同一流会话只发一次 running；重新建流（generation 变化）后重发
                    self._on_first_frame()

                # 只有写入成功后才递增序号,保证与视频流物理帧位置一一对应
                current_seq = self.frame_seq
                self.frame_seq += 1

                cur_fps = self._measured_fps()
                fps_sum += cur_fps
                loop_times += 1

                sink = self._get_sink()
                if sink is None:
                    if not self._no_sink_warned:
                        self._no_sink_warned = True
                        logger.warning("未注入输出 sink, 帧结果被丢弃 (client_id=%s)", self.client_id)
                else:
                    message = build_frame_message(
                        job_id=self.job_id,
                        generation=self.stream_generation,
                        frame_id=current_seq,
                        captured_at=_now_iso(),
                        fps=self.fps,
                        measured_fps=cur_fps,
                        speed=speed,
                        avg_speed=avg_speed,
                        items_info=items_info,
                        seen_tracks=self.seen_tracks,
                        img_height=h,
                    )
                    legacy_payload = None
                    if sink.wants_legacy_payload:
                        legacy_payload = self._legacy_frame_payload(
                            current_seq, cur_fps, speed, avg_speed, str(time.time()),
                            items_info, processed_frame,
                        )
                    sink.on_frame(self.client_id, message, legacy_payload)

                logger.debug("ffmpeg写入耗时: %.2f ms, fps: %.2f", buffer_dur, cur_fps)
                last_update_time = time.time()

            except queue.Empty:
                continue
            except Exception as e:
                logger.error("视频编码/发送线程错误: %s", e)
                break

        logger.info("视频编码/发送结束, 平均FPS: %.2f, 输出帧数: %d",
                    fps_sum / loop_times if loop_times else 0, self.frame_seq)

    def send_process(self, speed, avg_speed, processed_frame, items_info):
        item = (speed, avg_speed, processed_frame, items_info)
        try:
            self.queue.put_nowait(item)
            return True
        except queue.Full:
            # 编码线程跟不上,丢掉最旧的一帧（输出流会跳帧）
            self.dropped_frames += 1
            now = time.time()
            if now - self._last_drop_warn > 5.0:
                self._last_drop_warn = now
                logger.warning(
                    "编码队列已满, 累计丢弃 %d 帧 (client_id=%s): 编码/上行跟不上处理速度",
                    self.dropped_frames, self.client_id,
                )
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

    def send_img(self, items_info):
        """
        根据items_info判断当前是否发送图像给后端, false表示不发送, true表示发送

        默认行为与改造前一致：只要命中送图类别（或车辆数超阈值）**就该帧发图**,
        不做任何节流 —— 后端拿这张图生成事件,它无法指定要哪一帧,
        漏发就会造成"有事件、无图片"。
        VP_IMG_SEND_MIN_INTERVAL > 0 时才启用按类别节流（非必要不要开）。
        VP_IMG_SEND_ENABLE=false 可整体关闭送图（仅用于排障）。
        """
        if not self.img_send_enable:
            return False
        now = time.time() if self.img_send_interval > 0 else 0.0
        vehicle_classes = ['garbage truck', 'watering truck', 'car', 'truck']
        vehicle_count = 0
        for item in items_info:
            class_name = item['class_name']
            # 如果检测到的类别在指定的类别列表中,则发送图像
            if class_name in self.classes_to_send:
                if self.img_send_interval > 0:
                    # 仅在显式开启节流时生效
                    if now - self._img_last_sent.get(class_name, 0.0) < self.img_send_interval:
                        continue
                    self._img_last_sent[class_name] = now
                logger.debug("检测到指定类别: %s, 发送图像", class_name)
                return True
            # 如果检测到的类别是车辆类,则计数,如果数量超过阈值,则发送图像
            if class_name in vehicle_classes:
                vehicle_count += 1
                if vehicle_count >= 10:
                    logger.debug("检测到车辆数量超过阈值: %d, 发送图像", vehicle_count)
                    return True
        return False

    def rtsp_to_hls(self, rtsp_url: str, hls_port: int = 8888) -> str:
        """
        将 RTSP 地址转换为 MediaMTX 的 HLS 地址。
        例如：
            rtsp://127.0.0.1:8554/live/001
            -> http://127.0.0.1:8888/live/001/index.m3u8
        注意：RTSP 的路径会被原样保留,但端口和 scheme 会被替换。
        """
        parsed = urlparse(rtsp_url)
        # 提取主机名（忽略端口,因为 HLS 使用新端口）
        host = parsed.hostname
        # 提取路径（不包含查询参数,MediaMTX 的 HLS 路径通常不包含查询）
        path = parsed.path.rstrip('/')  # 去掉末尾斜杠,避免双斜杠
        # 构建 HLS URL
        hls_url = f"http://{host}:{hls_port}{path}/index.m3u8"
        return hls_url

    def stop(self):
        self.running = False
        self.thread.join(timeout=1.0)
        if self.ffmpeg_proc is not None:
            try:
                self.ffmpeg_proc.stdin.close()
                self.ffmpeg_proc.wait(timeout=2.0)
            except Exception:
                try:
                    self.ffmpeg_proc.kill()
                except Exception:
                    pass
        self.ffmpeg_proc = None
        self._close_ffmpeg_log()
