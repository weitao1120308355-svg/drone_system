"""
AlgoService - 算法服务的总装配与业务入口。

它把四样东西连起来：
  任务表 JobRegistry  ←→  WorkerPool（池模式）/ StreamService（内联模式）
  FrameHub            ←→  WebSocket 连接
  CallbackDispatcher  ←→  调用方回调地址

约束：不写库、不存图、不录像，所有状态都在内存里。
"""

import os
import threading
import time
import uuid
from typing import Optional

from vp.api import errors
from vp.api.callback import CallbackDispatcher
from vp.api.config import SERVICE_VERSION, Settings
from vp.api.hub import FrameHub
from vp.api.registry import JobRegistry, JobRecord, now_iso
from vp.api.sinks import HubSink
from vp.logging_config import setup_logger

logger = setup_logger()

# 与检测模型类别顺序一致（detector.CN_Classes 的英文名）。
# 可用 ALGO_CATEGORIES="a,b,c" 覆盖，避免为了列个清单在 API 进程里加载模型占显存。
DEFAULT_CATEGORIES = [
    "trash", "person", "cleaner", "garbage truck", "watering truck",
    "car", "truck", "Road cracks", "Road signs", "muck", "Road Marking Anomaly",
]


def _categories() -> list:
    raw = os.getenv('ALGO_CATEGORIES', '').strip()
    if not raw:
        return list(DEFAULT_CATEGORIES)
    return [x.strip() for x in raw.split(',') if x.strip()]


class AlgoService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.registry = JobRegistry(settings.job_retention_s)
        self.hub = FrameHub(
            max_per_job=settings.ws_max_connections_per_job,
            buffer_frames=settings.ws_buffer_frames,
        )
        self.callback = CallbackDispatcher(settings.callback_timeout_s)

        # 算法服务用独立实例，不复用 vp.streaming.stream_service（那个会加载 LLM_Analyzer）
        from vp.streaming.service import StreamService

        self.stream_service = StreamService(with_analyzer=False, algo_mode=True)
        self.stream_service.worker_procs = settings.worker_procs
        self.stream_service.streams_per_proc = settings.streams_per_proc
        self.stream_service.max_streams = settings.max_streams
        self.stream_service.sink = HubSink(self)          # 内联模式输出
        self.stream_service.set_pool_handlers(self)

        self.llm = None
        self._t0 = time.monotonic()
        self._running = False
        self._janitor = None

    # ------------------------------------------------------------ 生命周期
    def start(self):
        # worker 进程要据此切换输出通道（spawn 继承父进程环境）
        os.environ['VP_OUTPUT_MODE'] = 'algo'
        self._running = True

        self.stream_service.bootstrap()
        self.callback.start()

        if self.settings.llm_enable:
            from vp.llm.client import LLMClient
            try:
                self.llm = LLMClient(
                    model=os.getenv('VP_OLLAMA_MODEL', 'qwen3.5:9b'),
                    timeout_s=self.settings.llm_timeout_s,
                )
                logger.info("LLM 已启用: model=%s", self.llm.model)
            except Exception as e:
                self.llm = None
                logger.error("LLM 初始化失败, /v1/analyze 将返回 LLM_DISABLED: %s", e)

        self._janitor = threading.Thread(target=self._purge_loop, daemon=True, name="algo-janitor")
        self._janitor.start()

    def shutdown(self):
        if not self._running:
            return
        self._running = False
        logger.info("算法服务正在关闭: 停止 worker 进程池")
        try:
            self.stream_service.shutdown()
        except Exception as e:
            logger.error("关闭进程池失败: %s", e)
        try:
            self.callback.stop(timeout=3.0)
        except Exception:
            pass

    def _purge_loop(self):
        while self._running:
            time.sleep(5.0)
            try:
                self.registry.purge_expired()
            except Exception as e:
                logger.error("清理过期任务失败: %s", e)

    # ------------------------------------------------------------ 输出 handlers
    def on_frame(self, job_id, message):
        rec = self.registry.get(job_id)
        if rec is None:
            return
        self.registry.update(
            job_id,
            generation=message.get('generation'),
            last_frame_id=message.get('frame_id'),
            measured_fps=message.get('measured_fps'),
        )
        self.hub.publish(job_id, message)

    def on_reset(self, job_id, message):
        rec = self.registry.get(job_id)
        if rec is None:
            return
        self.registry.update(job_id, generation=message.get('generation'))
        self.hub.publish(job_id, message)
        logger.warning("任务 %s 流会话重置: generation=%s reason=%s",
                       job_id, message.get('generation'), message.get('reason'))

    def on_state(self, job_id, state, detail):
        rec = self.registry.get(job_id)
        if rec is None:
            logger.debug("收到未知任务的 state: job_id=%s state=%s", job_id, state)
            return
        detail = detail or {}

        if state == 'running':
            fields = {}
            if detail.get('generation'):
                fields['generation'] = detail['generation']
            if detail.get('first_frame_at') and not rec.first_frame_at:
                fields['first_frame_at'] = detail['first_frame_at']
            rec = self.registry.set_state(job_id, 'running', **fields)
            payload = rec.state_payload()
            if detail.get('reset'):
                payload['reset'] = True
                payload['reason'] = detail.get('reason') or 'ffmpeg_restart'
        elif state == 'stopped':
            rec = self.registry.set_state(
                job_id, 'stopped',
                duration_s=detail.get('duration_s'),
                last_frame_id=detail.get('last_frame_id'),
            )
            payload = rec.state_payload()
        elif state == 'failed':
            rec = self.registry.set_state(
                job_id, 'failed',
                fail_reason=detail.get('reason') or 'unknown',
                last_frame_id=detail.get('last_frame_id'),
            )
            payload = rec.state_payload()
        else:
            logger.debug("忽略未知状态: job_id=%s state=%s", job_id, state)
            return

        self._publish_state(job_id, payload)
        if rec.callback_url:
            self.callback.send(rec.callback_url, 'stream.state', job_id, payload)
        logger.info("任务 %s 状态: %s", job_id, rec.state)

    def _publish_state(self, job_id, payload):
        self.hub.publish(job_id, {
            'type': 'stream.state',
            'job_id': job_id,
            'ts': now_iso(),
            'data': payload,
        })

    # ------------------------------------------------------------ 6.1 启动
    def create_job(self, req) -> JobRecord:
        job_id = req.job_id or uuid.uuid4().hex
        stream_key = req.stream_key or job_id

        active = self.registry.active_count()
        if active >= self.settings.max_streams:
            raise errors.too_many_streams(job_id)

        if not self.settings.rtsp_push_base:
            raise errors.no_capacity("RTSP_PUSH_BASE 未配置, 无法推流", job_id)

        rec = JobRecord(
            job_id=job_id,
            rtsp_url=req.rtsp_url,
            stream_key=stream_key,
            zoom_factor=req.zoom_factor,
            height_bias=req.height_bias,
            device_id=req.device_id,
            enable_ocr=req.enable_ocr,
            fps=self.settings.stream_fps,
            callback_url=req.callback_url,
            publish_url=self.settings.publish_url(stream_key),
        )
        if not self.registry.add(rec):
            raise errors.job_exists(job_id)

        params = {
            'client_id': job_id,
            'job_id': job_id,
            'rtsp_url': req.rtsp_url,
            'stream_key': stream_key,
            'zoom_factor': req.zoom_factor,
            'height_bias': req.height_bias,
            'device_id': req.device_id,
            'enable_ocr': req.enable_ocr,
            'ocr': req.enable_ocr,
            'task_name': req.task_name or '',
            'start_time': time.time(),
            # 算法服务三不做：不截图判断事件、不写本地视频、不落库
            'enable_snapshot': False,
            'enable_local_video': False,
            'encode_fps': self.settings.stream_fps,
        }

        try:
            started = self.stream_service.start_stream(params)
        except Exception as e:
            self.registry.remove(job_id)
            raise errors.no_capacity(f"启动失败: {e}", job_id)

        if started is None:
            self.registry.remove(job_id)
            raise errors.no_capacity("显存不足或没有存活的 worker", job_id)

        rec.worker_idx = started if isinstance(started, int) else None
        logger.info("任务已受理: job_id=%s rtsp=%s stream_key=%s worker=%s",
                    job_id, req.rtsp_url, stream_key, rec.worker_idx)
        return rec

    # ------------------------------------------------------------ 6.4 停止
    def stop_job(self, job_id, wait_s=10.0) -> JobRecord:
        rec = self.registry.get(job_id)
        if rec is None:
            raise errors.job_not_found(job_id)
        if rec.is_terminal:
            return rec                     # 幂等

        self.registry.set_state(job_id, 'stopping')
        try:
            self.stream_service.stop_stream(job_id, job_id)
        except Exception as e:
            logger.error("停止任务 %s 失败: %s", job_id, e)

        rec = self.registry.wait_terminal(job_id, wait_s)
        if rec is None:
            raise errors.job_not_found(job_id)
        return rec

    # ------------------------------------------------------------ 6.5 遥测
    def telemetry(self, job_id, payload):
        rec = self.registry.get(job_id)
        if rec is None:
            raise errors.job_not_found(job_id)
        self.stream_service.drone_info(payload, job_id)
        return rec

    # ------------------------------------------------------------ 6.8 健康
    def health(self) -> dict:
        pool = self.stream_service.pool
        if pool is not None:
            st = pool.status()
            worker_procs = st['size']
            alive = st['alive']
            ready = st['ready']
            backlog = st['backlog']
        else:
            worker_procs = 1
            alive = 1 if self._running else 0
            ready = 1 if self._running else 0
            backlog = 0

        if alive == 0:
            status = 'down'
        elif ready < worker_procs or alive < worker_procs:
            status = 'degraded'
        else:
            status = 'ok'

        from vp.runtime.pool import free_vram_mb
        return {
            'status': status,
            'uptime_s': round(time.monotonic() - self._t0, 1),
            'active_streams': self.registry.active_count(),
            'max_streams': self.settings.max_streams,
            'worker_procs': worker_procs,
            'workers_alive': alive,
            'workers_ready': ready,
            'vram_free_mb': free_vram_mb(),
            'queue_backlog': backlog,
            'llm_enabled': self.llm is not None,
        }

    # ------------------------------------------------------------ 6.9 能力
    def capabilities(self) -> dict:
        return {
            'version': SERVICE_VERSION,
            'api_version': 'v1',
            'frame_schema': 'v1',
            'max_streams': self.settings.max_streams,
            'fps': self.settings.stream_fps,
            'categories': _categories(),
            'ocr': {'enabled': True},
            'llm': {
                'enabled': self.llm is not None,
                'model': getattr(self.llm, 'model', None) if self.llm is not None
                else (os.getenv('VP_OLLAMA_MODEL') if self.settings.llm_enable else None),
                'timeout_s': self.settings.llm_timeout_s,
            },
        }
