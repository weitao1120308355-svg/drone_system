"""
异步帧编码/发送器 - 后台线程编码, 将图片编码为H264,发送给流媒体服务器
其余元数据依旧通过socketio发送
"""
import subprocess
import queue
import threading
import time
from urllib.parse import urlparse, urlunparse
import cv2
import os
from vp.logging_config import setup_logger
logger = setup_logger()



class AsyncStreamEncoder:
    def __init__(self, client_id, stream_service, max_queue_size=30, mode='MP4', fps=30,
                 rtsp_base_url='rtsp://192.168.1.220:8554/live', device_id="001"):
        self.client_id = client_id
        self.device_id = device_id
        self.stream_service = stream_service  # 持有引用，emit 时延迟获取 socketio
        self.queue = queue.Queue(maxsize=max_queue_size)
        self.running = True
        self.mode = mode
        self.fps = fps
        #self.interval = 1 / fps
        self.rtsp_base_url = os.getenv('MEDIAMTX_RTSP', 'rtsp://192.168.1.220:8554/live')
        self.rtsp_url = f"{self.rtsp_base_url}/{self.client_id}/{self.device_id}"

        self.hls_url = self.rtsp_to_hls(self.rtsp_url, hls_port=8888)
        self.stream_played = False  # 标记流是否已播放过，避免重复发送 stream_prepared


        # FFmpeg子进程相关，首帧到达后才真正启动（需要知道宽高）
        self.ffmpeg_proc = None
        self.frame_width = None
        self.frame_height = None
        self.frame_seq = 0  # 单调递增序号，只在真正写入ffmpeg成功后才+1，供后端做帧级对齐

        self.thread = threading.Thread(target=self._encoder_worker, daemon=True)
        self.thread.start()

    def _start_ffmpeg(self, width, height):
        """启动FFmpeg子进程，硬件编码H.264并推流到MediaMTX"""
        cmd = [
            r'D:\ffmpeg\ffmpeg-n6.1.3-win64-gpl-6.1\bin\ffmpeg.exe',
            '-y',
            '-f', 'rawvideo',
            '-pix_fmt', 'bgr24',
            '-s', f'{width}x{height}',
            '-r', str(self.fps),
            '-i', '-',
            '-c:v', 'h264_nvenc',
            '-preset', 'p4',
            '-tune', 'll',
            '-b:v', '2M',
            '-g', str(self.fps * 2),
            '-pix_fmt', 'yuv420p',
            '-f', 'rtsp',
            '-rtsp_transport', 'tcp',
            self.rtsp_url,
        ]
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        # 消费stderr，避免管道缓冲区写满导致FFmpeg卡死
        threading.Thread(target=self._drain_stderr, args=(proc,), daemon=True).start()
        logger.info("FFmpeg推流已启动: %s (%dx%d)", self.rtsp_url, width, height)
        return proc

    def _drain_stderr(self, proc):
        try:
            for line in proc.stderr:
                logger.debug("[ffmpeg:%s] %s", self.client_id, line.decode(errors='ignore').rstrip())
        except Exception:
            pass

    def _restart_ffmpeg(self):
        if self.ffmpeg_proc is not None:
            try:
                self.ffmpeg_proc.kill()
            except Exception:
                pass
        self.frame_seq = 0  # FFmpeg重启后编码器PTS会归零，序号需要同步重置
        self.ffmpeg_proc = self._start_ffmpeg(self.frame_width, self.frame_height)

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
                    # 分辨率变化（例如变焦切换导致输出尺寸改变），需要重启编码器
                    logger.warning("检测到分辨率变化 %dx%d -> %dx%d，重启FFmpeg",
                                    self.frame_width, self.frame_height, w, h)
                    self.frame_width, self.frame_height = w, h
                    self._restart_ffmpeg()


                

                buffer_start = time.time()
                try:
                    self.ffmpeg_proc.stdin.write(processed_frame.tobytes())
                except (BrokenPipeError, OSError) as e:
                    logger.error("FFmpeg管道写入失败，尝试重启: %s", e)
                    self._restart_ffmpeg()
                    continue
                buffer_dur = (time.time() - buffer_start) * 1e3


                if not self.stream_played:
                    # 仅在首次启动时发送 stream_prepared，避免重复发送
                    socketio = getattr(self.stream_service, '_socketio', None)
                    if socketio is not None:
                        socketio.emit('stream_prepared', {
                            'client_id': self.client_id,
                            'hls_url': self.hls_url,
                            'rtsp_url': self.rtsp_url
                        }, room=self.client_id)
                        logger.info("已发送 stream_prepared 事件, RTSP地址: %s, HLS地址: %s", self.rtsp_url, self.hls_url)
                        self.stream_played = True
                    else:
                        logger.warning("socketio 未就绪, stream_prepared 未发送")


                # 只有写入成功后才递增序号，保证与视频流物理帧位置一一对应
                current_seq = self.frame_seq
                self.frame_seq += 1

                cur_fps = 1 / ((time.time() + 0.0001) - last_update_time)
                fps_sum += cur_fps
                loop_times += 1
                cur_time = str(time.time())

                # 延迟获取 socketio（避免初始化时为 None）
                socketio = getattr(self.stream_service, '_socketio', None)
                if socketio is not None:

                    #判断当前是否要发送图片
                    send_img_flag = self.send_img(items_info)
                    if send_img_flag:
                        ok, buffer = cv2.imencode('.jpg', processed_frame, [cv2.IMWRITE_JPEG_QUALITY, 75])
                        if ok:
                            frame_bytes = buffer.tobytes()
                        else:
                            logger.warning("事件帧JPEG编码失败, client_id=%s, seq=%d", self.client_id, current_seq)

                    socketio.emit('new_frame', {
                        'frame':frame_bytes if send_img_flag else b'',
                        'client_id': self.client_id,
                        'frame_seq': current_seq,               # 对齐键，供后端匹配解码出的对应帧
                        'frame_pts_us': current_seq / self.fps * 1e6,  # 理论播放时刻
                        'fps': cur_fps,
                        'Speed': speed,
                        'avgSpeed': avg_speed,
                        'cur_time': cur_time,
                        'items_info': items_info,
                    }, room=self.client_id)
                else:
                    logger.warning("socketio 未就绪，元数据未发送")

                logger.debug("ffmpeg写入耗时: %.2f ms, fps: %.2f", buffer_dur, cur_fps)
                last_update_time = time.time()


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

    def send_img(self, items_info):
        """
        根据items_info判断当前是否发送图像给后端, false表示不发送, true表示发送
        """
        classes_to_send = ['muck', 'trash', 'garbage truck', 'watering truck', 'cleaner', 'Road cracks', 'Road Marking Anomaly']
        vehicle_classes = ['garbage truck', 'watering truck', 'car', 'truck']
        vehicle_count = 0
        for item in items_info:
            # 如果检测到的类别在指定的类别列表中，则发送图像
            if item['class_name'] in classes_to_send:
                logger.info("检测到指定类别: %s, 发送图像", item['class_name'])
                return True
            # 如果检测到的类别是车辆类，则计数，如果数量超过阈值，则发送图像
            if item['class_name'] in vehicle_classes:
                vehicle_count += 1
                if vehicle_count >= 10:
                    logger.info("检测到车辆数量超过阈值: %d, 发送图像", vehicle_count)
                    return True
        return False





    def rtsp_to_hls(self, rtsp_url: str, hls_port: int = 8888) -> str:
        """
        将 RTSP 地址转换为 MediaMTX 的 HLS 地址。
        例如：
            rtsp://127.0.0.1:8554/live/001
            -> http://127.0.0.1:8888/live/001/index.m3u8
        注意：RTSP 的路径会被原样保留，但端口和 scheme 会被替换。
        """
        parsed = urlparse(rtsp_url)
        # 提取主机名（忽略端口，因为 HLS 使用新端口）
        host = parsed.hostname
        # 提取路径（不包含查询参数，MediaMTX 的 HLS 路径通常不包含查询）
        path = parsed.path.rstrip('/')  # 去掉末尾斜杠，避免双斜杠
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
                self.ffmpeg_proc.kill()