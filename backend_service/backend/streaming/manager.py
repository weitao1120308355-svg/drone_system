"""任务表 + 起流/停流/终态的完整流程（文档 7.1～7.4）。

JobManager 只维护 client_id → StreamJob 的表，并负责把
"前端事件 → 算法服务调用 → WS 回调" 这条链路串起来。表会被多个线程同时访问：
起流/停流来自 Socket.IO 处理线程，帧与状态来自算法客户端的 WS 线程，所以全部加锁。
"""

import os
import threading
import time
from collections import OrderedDict
from datetime import datetime

import httpx
from sqlalchemy.exc import SQLAlchemyError

from backend.core.logging import setup_logger

from backend.streaming import telemetry, mock_telemetry
from backend.algo.client import AlgoError
from backend.config import (DEFAULT_DEVICE_ID, DEFAULT_HEIGHT_BIAS, DEFAULT_TASK_NAME,
                            DEFAULT_ZOOM_FACTOR)
from backend.events.store import EventStore
from backend.capture.grabber import FrameGrabber
from backend.streaming.job import StreamJob
from backend.capture.recorder import VideoRecorder, cleanup_video_results

logger = setup_logger(__name__)


class JobManager:

    def __init__(self, settings, socketio, algo, analysis):
        self._settings = settings
        self._socketio = socketio
        self._algo = algo
        self._analysis = analysis

        self._jobs = {}
        self._by_job = {}
        # client_id -> EventStore。终态后流从任务表移除，但分析线程还要用它取触发帧号
        self._stores = OrderedDict()
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ 查询
    def get(self, client_id):
        with self._lock:
            return self._jobs.get(client_id)

    def get_by_job_id(self, job_id):
        with self._lock:
            return self._by_job.get(job_id)

    def is_active(self, job_id):
        job = self.get_by_job_id(job_id)
        return job is not None and not job.finalized

    def active_starts(self):
        """/api/inspections 的 active 判定：存在活动流的 (session_id, started_at)。"""
        with self._lock:
            return {(job.client_id, job.started_at)
                    for job in self._jobs.values() if not job.finalized}

    def active_jobs(self):
        with self._lock:
            return [job for job in self._jobs.values() if not job.finalized]

    def frame_id_of(self, session_id, folder):
        """某事件目录的触发帧号：流已结束时从保留下来的 EventStore 里取。"""
        job = self.get(session_id)
        store = job.store if job is not None and job.store is not None else None
        if store is None:
            with self._lock:
                store = self._stores.get(session_id)
        if store is None:
            return None
        return store.frame_id_of(session_id, folder)

    # ------------------------------------------------------------------ 起流
    def start(self, client_id, data):
        # 延迟导入：backend.db 在 import 时就按 VP_DB_PATH 建引擎，必须等 create_app 设好变量
        from backend.db.inspections import record_inspection_start

        data = data if isinstance(data, dict) else {}
        settings = self._settings

        previous = self.get(client_id)
        if previous is not None:
            logger.info('[%s] 起流前先停掉旧流 job_id=%s', client_id, previous.job_id)
            self.stop(client_id, notify=False, wait_terminal=settings.stop_wait_s)

        rtsp_url = data.get('rtsp_url') or settings.default_video
        if not rtsp_url:
            logger.error('[%s] 缺少RTSP地址；请在前端填写地址或设置 VP_DEFAULT_VIDEO', client_id)
            self._emit(client_id, 'stream_error', {'client_id': client_id, 'error': '缺少RTSP地址'})
            return

        device_id = ('%s' % data.get('device_id')) if data.get('device_id') is not None \
            else DEFAULT_DEVICE_ID
        height_bias = data.get('height_bias') \
            if data.get('height_bias') is not None else DEFAULT_HEIGHT_BIAS
        task_name = data.get('wayName')
        if not isinstance(task_name, str) or not task_name.strip():
            task_name = DEFAULT_TASK_NAME
        zoom_factor = self._zoom_from_task_name(task_name)
        video_id = data.get('jobId') or 'None'
        if not isinstance(video_id, str):
            video_id = str(video_id)

        started_at = datetime.now()
        started_at_str = started_at.strftime('%Y-%m-%d_%H-%M-%S-%f')
        self._write_start_marker(client_id, started_at_str)
        try:
            record_inspection_start(client_id, started_at, task_name)
        except SQLAlchemyError as exc:
            logger.warning('[%s] 无法记录巡检任务: %s', client_id, exc)

        job_id = '%s-%d' % (client_id, int(time.time() * 1000))
        job = StreamJob(
            settings=settings,
            socketio=self._socketio,
            client_id=client_id,
            job_id=job_id,
            video_id=video_id,
            rtsp_url=rtsp_url,
            task_name=task_name,
            device_id=device_id,
            zoom_factor=zoom_factor,
            height_bias=height_bias,
            started_at=started_at,
            started_at_str=started_at_str,
        )
        job.store = EventStore(settings, self._socketio, client_id)

        payload = {
            'rtsp_url': rtsp_url,
            'job_id': job_id,
            'stream_key': job_id,
            'zoom_factor': zoom_factor,
            'height_bias': height_bias,
            'device_id': device_id,
            'task_name': task_name,
            'enable_ocr': True,
        }
        logger.info('[%s] 起流 rtsp=%s job_id=%s stream_key=%s zoom=%s device=%s',
                    client_id, rtsp_url, job_id, job.stream_key, zoom_factor, device_id)

        try:
            body = self._algo.create_stream(payload)
        except AlgoError as exc:
            if exc.status == 409:
                logger.warning('[%s] job_id 冲突，DELETE 后重试一次: %s', client_id, job_id)
                try:
                    self._algo.delete_stream(job_id)
                    body = self._algo.create_stream(payload)
                except AlgoError as retry_exc:
                    self._report_error(client_id, retry_exc)
                    return
            else:
                self._report_error(client_id, exc)
                return

        job.state = (body or {}).get('state') or 'starting'
        with self._lock:
            self._jobs[client_id] = job
            self._by_job[job_id] = job

        self._emit(client_id, 'stream_started',
                   {'client_id': client_id, 'started_at': started_at_str})
        self._algo.subscribe(job_id)
        job.start_pipeline()

        # GPS 位置模拟：没真机时按 BE_MOCK_TELEMETRY 生成遥测，走与前端完全相同的链路
        mock = mock_telemetry.load_from_env()
        if mock is not None:
            mock_telemetry.start_feeder(self, client_id, job, mock)

    # ------------------------------------------------------------------ 停流
    def stop(self, client_id, data=None, notify=True, wait_terminal=None):
        job = self.get(client_id)
        if job is None:
            if notify:
                # 流未注册（起流失败 / 还没处理完）：直接回完成信号，前端不卡在"停止中"
                self._emit(client_id, 'video_finished', {'client_id': client_id})
            return

        if notify:
            self._emit(client_id, 'stream_stopping', {'client_id': client_id})
        job.stop_requested = True
        if not notify:
            job.silent = True

        logger.info('[%s] 停流 job_id=%s', client_id, job.job_id)
        code, body = None, None
        try:
            code, body = self._algo.delete_stream(job.job_id)
        except AlgoError as exc:
            logger.error('[%s] DELETE 失败 job_id=%s: %s', client_id, job.job_id, exc.message)
            if exc.status == 0:
                # 算法服务都连不上，不会有终态消息来了，直接收尾
                self._finalize(job, 'stopped', {'reason': 'delete_failed'})
                return

        if code in (200, 404):
            state = (body or {}).get('state') or 'stopped'
            self._finalize(job, state if state in ('stopped', 'failed') else 'stopped', body or {})
            return

        # 202 / 异常：等 WS 的终态消息，不要重复 DELETE（文档 7.3）
        logger.info('[%s] 算法服务仍在停止中(%s)，等待终态消息', client_id, code)
        if wait_terminal:
            if not job.finished.wait(timeout=wait_terminal):
                logger.warning('[%s] %.0fs 内没等到终态，强制收尾', client_id, wait_terminal)
                self._finalize(job, 'stopped', {'reason': 'stop_timeout'})

    def disconnect(self, client_id):
        """浏览器断开：同样停流，但不再发任何 Socket 事件（房间已空）。"""
        self.stop(client_id, notify=False)

    def drone_info(self, client_id, data):
        job = self.get(client_id)
        if job is None:
            return
        payload = telemetry.handle(self._socketio, client_id, job, data)
        # 漏了这一步，帧里的 geo 永远是空的（文档 8.7 第 4 步）
        if payload and job.state == 'running':
            try:
                self._algo.push_telemetry(job.job_id, payload)
            except AlgoError as exc:
                logger.error('[%s] 遥测转发失败: %s', client_id, exc.message)

    # ------------------------------------------------------------------ 算法回调
    def on_algo_frame(self, job_id, message):
        job = self.get_by_job_id(job_id)
        if job is not None:
            job.on_frame(message)

    def on_algo_reset(self, job_id, message):
        job = self.get_by_job_id(job_id)
        if job is not None:
            job.on_reset(message)

    def on_algo_state(self, job_id, state, data):
        """WS 线程调用，不能阻塞：running 与终态都丢到独立线程处理。"""
        job = self.get_by_job_id(job_id)
        if job is None:
            return
        if state:
            job.state = state
        if state == 'running':
            threading.Thread(target=self._handle_running, args=(job, data),
                             name='prepared-%s' % job.client_id, daemon=True).start()
        elif state in ('stopped', 'failed'):
            threading.Thread(target=self._finalize, args=(job, state, data),
                             name='finalize-%s' % job.client_id, daemon=True).start()

    # ------------------------------------------------------------------ 内部流程
    def _handle_running(self, job, data):
        settings = self._settings
        generation = data.get('generation')
        with job.lock:
            if job.prepared_generation is not None and job.prepared_generation == generation:
                return
            job.prepared_generation = generation
            job.generation = generation or job.generation
            job.state = 'running'

        publish_url = ''
        try:
            detail = self._algo.get_stream(job.job_id) or {}
            publish_url = ((detail.get('publish') or {}).get('rtsp_url') or '')
        except AlgoError as exc:
            logger.error('[%s] 查询 publish 地址失败: %s', job.client_id, exc.message)
        if not publish_url:
            publish_url = '%s/%s' % (settings.mediamtx_rtsp, job.stream_key)
        hls_url = settings.hls_url_for(publish_url)
        job.publish_rtsp_url = publish_url
        job.hls_url = hls_url

        logger.info('[%s] running: publish=%s hls=%s generation=%s',
                    job.client_id, publish_url, hls_url, generation)

        # 先把抓图器挂上：它内部会等流出现（最多 BE_GRAB_TIMEOUT_S 秒）。
        # 如果等 HLS 可读（最多 5 秒）之后再挂，这段窗口里触发的事件会因为
        # 取不到图而被丢掉。
        self._start_grabber(job)

        if not self._wait_hls(hls_url):
            logger.error('[%s] HLS 5 秒内不可读，仍发送 stream_prepared: %s', job.client_id, hls_url)

        if job.finalized:
            return

        self._emit(job.client_id, 'stream_prepared', {
            'client_id': job.client_id,
            'rtsp_url': job.rtsp_url,
            'hls_url': hls_url,
            'job_id': job.job_id,
            'device_id': job.device_id,
            'stream_id': 'live/%s/%s' % (job.job_id, job.device_id),
        })

        self._start_recorder(job)

    def _start_grabber(self, job):
        """抓图器：重复的 running 消息不重复起进程。"""
        settings = self._settings
        if job.grabber is not None:
            return
        grabber = FrameGrabber(
            rtsp_url=job.publish_rtsp_url,
            fps=settings.stream_fps,
            buffer_frames=settings.grab_buffer_frames,
            start_timeout_s=settings.grab_timeout_s,
            last_frame_id=lambda: job.last_frame_id,
            name=job.client_id,
            ffmpeg_bin=settings.ffmpeg_bin,
        )
        job.grabber = grabber
        grabber.start()

    def _start_recorder(self, job):
        """录像器：HLS 可读之后再起，此时流一定已在 MediaMTX 上。"""
        settings = self._settings
        if job.recorder is not None:
            return
        out_path = settings.video_path('%s.mp4' % job.video_id)
        recorder = VideoRecorder(job.publish_rtsp_url, out_path, settings.ffmpeg_bin)
        job.recorder = recorder
        recorder.start()

    def _finalize(self, job, state, data):
        if job.finalized:
            return
        with job.lock:
            if job.finalized:
                return
            job.finalized = True
            job.state = state

        logger.info('[%s] 终态 state=%s reason=%s 持续=%.1fs last_frame_id=%s',
                    job.client_id, state, (data or {}).get('reason'),
                    time.time() - job.start_time, job.last_frame_id)

        job.stop_pipeline()
        job.stop_children()          # 1. 停抓图器与录像器
        job.flush_events()           # 2. 没凑满 4 张图的事件收尾入库

        if state == 'failed':
            reason = (data or {}).get('reason') or '任务异常终止'
            error = self._fail_message(reason)
            self._emit(job.client_id, 'stream_error',
                       {'client_id': job.client_id, 'error': error})

        # 4. video_finished：正常停止、失败、断连都发（silent 时由 _emit 拦掉）
        self._emit(job.client_id, 'video_finished', {
            'client_id': job.client_id,
            'job_id': job.video_id,
            'start_time': job.started_at.strftime('%Y-%m-%d %H:%M:%S'),
            'task_name': job.task_name,
            'device_id': job.device_id,
        })

        # 5. 交给分析线程
        try:
            self._analysis.enqueue(job.client_id)
        except Exception as exc:
            logger.error('[%s] 分析入队失败: %s', job.client_id, exc)

        # 6. 从任务表移除 + 清理录像目录
        with self._lock:
            if self._jobs.get(job.client_id) is job:
                self._jobs.pop(job.client_id, None)
            self._by_job.pop(job.job_id, None)
            self._stores[job.client_id] = job.store
            while len(self._stores) > 32:
                self._stores.popitem(last=False)
        self._algo.unsubscribe(job.job_id)
        cleanup_video_results(self._settings.abs_path(self._settings.video_dir))
        job.close()
        job.finished.set()

    def shutdown_all(self):
        """进程退出：停掉所有活动流，别在算法服务那边留任务。"""
        jobs = self.active_jobs()
        if jobs:
            logger.info('进程退出，停止 %d 路活动流', len(jobs))
        for job in jobs:
            job.silent = True
            job.stop_requested = True
            try:
                self._algo.delete_stream(job.job_id)
            except AlgoError as exc:
                logger.warning('退出时停止 %s 失败: %s', job.job_id, exc.message)
            job.stop_pipeline()
            job.stop_children()
            job.close()
        with self._lock:
            self._jobs.clear()
            self._by_job.clear()

    # ------------------------------------------------------------------ 小工具
    def _emit(self, client_id, event, payload):
        if self._socketio is None:
            return
        job = self.get(client_id)
        if job is not None and job.silent:
            return
        try:
            self._socketio.emit(event, payload, room=client_id)
        except Exception as exc:
            logger.debug('[emit] %s 推送失败: %s', event, exc)

    def _report_error(self, client_id, exc):
        """文档 7.1 第 5 步的错误映射。"""
        status, code, message = exc.status, exc.code or '', exc.message or ''
        if status == 401:
            logger.error('算法服务 API Key 不一致：BE_ALGO_API_KEY 与 ALGO_API_KEY 不同')
            error = message or '算法服务鉴权失败'
        elif status == 429:
            error = '算法服务路数已满，请稍后再试'
        elif status == 503 and code == 'LLM_DISABLED':
            logger.warning('算法服务未启用 LLM，不影响本次起流')
            return
        elif status == 503:
            error = '显存不足，请先停止部分流后重试'
        elif status == 0:
            error = '算法服务不可用'
        else:
            error = message or '起流失败'
        logger.error('[%s] 起流被拒 status=%s code=%s: %s', client_id, status, code, error)
        self._emit(client_id, 'stream_error', {'client_id': client_id, 'error': error})

    @staticmethod
    def _fail_message(reason):
        if reason == 'ffmpeg_restart_limit':
            return '推流反复中断（ffmpeg_restart_limit），请查看算法服务日志 logs/ffmpeg-*.log'
        if reason == 'worker_crashed':
            return '算法进程异常退出（worker_crashed），请查看算法服务日志'
        return reason

    @staticmethod
    def _zoom_from_task_name(task_name):
        """旧规则：从"…-8倍"里取倒数第二个字符当倍率，解析失败用 8（文档 7.1）。"""
        try:
            return int(task_name[-2])
        except (TypeError, ValueError, IndexError):
            return DEFAULT_ZOOM_FACTOR

    def _write_start_marker(self, client_id, started_at_str):
        from backend.db.inspections import INSPECTION_START_FILE

        session_dir = self._settings.snapshot_path(client_id)
        try:
            os.makedirs(session_dir, exist_ok=True)
            with open(os.path.join(session_dir, INSPECTION_START_FILE), 'w',
                      encoding='ascii') as handle:
                handle.write(started_at_str)
        except OSError as exc:
            logger.warning('[%s] 无法保存巡检开始时间: %s', client_id, exc)

    @staticmethod
    def _wait_hls(url, timeout_s=5.0):
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                with httpx.Client(timeout=1.0) as client:
                    if client.get(url).status_code == 200:
                        return True
            except Exception:
                pass
            time.sleep(0.2)
        return False
