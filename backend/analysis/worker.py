"""VLM 分析编排：流结束后把待分析事件逐个丢给算法服务的 /v1/analyze，再回填数据库。

与旧单体 LLM_Analyzer 的区别（文档 8.6）：
- 不自己调 Ollama，调算法服务的 POST /v1/analyze；
- 分析顺序仍是"事件目录名倒序"，逐个处理（算法服务内部也串行）。
"""

import base64
import os
import queue
import threading
import time

from backend.adapters.llm import event_folder_order, extract_info, parse_analyze_result
from backend.adapters.logging import setup_logger

from backend.algo.client import AlgoError

logger = setup_logger(__name__)


class AnalysisWorker:

    def __init__(self, settings, algo, socketio, frame_id_lookup=None):
        self._settings = settings
        self._algo = algo
        self._socketio = socketio
        self._frame_id_lookup = frame_id_lookup or (lambda session_id, folder: None)

        self._queue = queue.Queue()
        self._stop = threading.Event()
        self._thread = None

    # ------------------------------------------------------------------ 生命周期
    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name='analysis-worker', daemon=True)
        self._thread.start()
        logger.info('VLM 分析线程已启动')

    def stop(self):
        self._stop.set()
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=5)

    def enqueue(self, client_id):
        if not client_id:
            return
        self._queue.put(client_id)
        logger.info('已排队分析 session=%s', client_id)

    def set_frame_id_lookup(self, lookup):
        """由 JobManager 注入：根据 (session_id, 事件目录) 取触发帧号。"""
        self._frame_id_lookup = lookup or (lambda session_id, folder: None)

    # ------------------------------------------------------------------ 主循环
    def _run(self):
        while not self._stop.is_set():
            try:
                client_id = self._queue.get(timeout=0.5)
            except queue.Empty:
                continue
            if client_id is None:
                break
            try:
                self._analyze_client(client_id)
            except Exception as exc:
                logger.exception('分析 session=%s 失败: %s', client_id, exc)

    def _analyze_client(self, client_id):
        from backend.db.repo import pending_event_folders

        pending = pending_event_folders(client_id)
        if not pending:
            logger.info('session=%s 没有待分析事件', client_id)
            return

        session_dir = self._settings.snapshot_path(client_id)
        try:
            names = [name for name in os.listdir(session_dir)
                     if name in pending and os.path.isdir(os.path.join(session_dir, name))]
        except OSError as exc:
            logger.error('读取事件目录失败 %s: %s', session_dir, exc)
            return

        names.sort(key=event_folder_order, reverse=True)
        logger.info('session=%s 待分析事件 %d 个', client_id, len(names))
        for name in names:
            if self._stop.is_set():
                return
            self._analyze_one(client_id, os.path.join(session_dir, name), name)

    def _analyze_one(self, client_id, event_dir, folder):
        item_id, class_name = extract_info(folder)
        if not class_name:
            logger.warning('无法从事件目录名提取类别，跳过: %s', folder)
            return

        images = self._load_images(event_dir)
        if not images:
            logger.warning('事件目录里没有截图，跳过: %s', folder)
            return

        prompt = self._read_txt(event_dir, folder)
        frame_id = self._frame_id_lookup(client_id, folder)
        payload = {
            'images': images,
            'template': class_name,
            'context': {
                'track_id': item_id,
                'category': class_name,
                'frame_id': frame_id,
            },
            'prompt': prompt,
        }

        started = time.time()
        try:
            status, body = self._algo.analyze(payload)
        except AlgoError as exc:
            if exc.status == 504:
                logger.warning('分析超时，重试一次 %s', folder)
                try:
                    status, body = self._algo.analyze(payload)
                except AlgoError as retry_exc:
                    logger.error('分析重试仍失败 %s: %s', folder, retry_exc.message)
                    return
            elif exc.status == 503 and exc.code == 'LLM_DISABLED':
                logger.warning('算法服务未启用 LLM，事件保持未分析: %s', folder)
                return
            else:
                logger.error('分析失败 %s: status=%s %s', folder, exc.status, exc.message)
                return
        cost = time.time() - started
        logger.info('分析完成 %s status=%s 耗时=%.1fs', folder, status, cost)

        raw = (body or {}).get('raw_markdown') or ''
        md_path = os.path.join(event_dir, 'analyze_results.md')
        try:
            with open(md_path, 'w', encoding='utf-8') as handle:
                handle.write(raw)
        except OSError as exc:
            logger.error('写 analyze_results.md 失败 %s: %s', md_path, exc)

        if not raw.strip():
            logger.warning('分析结果为空，不回填: %s', folder)
            return

        fields = {
            'is_real': body.get('is_real'),
            'analysis_confidence': body.get('analysis_confidence'),
            'severity': body.get('severity'),
        }
        if all(value is None for value in fields.values()):
            fields = parse_analyze_result(raw)

        from backend.db.repo import update_event_analysis

        if update_event_analysis(client_id, folder, analyze_result=raw, **fields):
            self._emit_done(client_id, folder)

    # ------------------------------------------------------------------ 工具
    def _load_images(self, event_dir):
        images = []
        for index in range(1, 5):
            path = os.path.join(event_dir, '%d.jpg' % index)
            if not os.path.exists(path):
                continue
            try:
                with open(path, 'rb') as handle:
                    encoded = base64.b64encode(handle.read()).decode('ascii')
            except OSError as exc:
                logger.warning('读取截图失败 %s: %s', path, exc)
                continue
            images.append('data:image/jpeg;base64,%s' % encoded)
        return images

    def _read_txt(self, event_dir, folder):
        """事件 txt 就是拼好的检测信息，作为 /v1/analyze 的自定义 prompt。"""
        path = os.path.join(event_dir, '%s.txt' % folder)
        try:
            with open(path, 'r', encoding='utf-8') as handle:
                return handle.read()
        except OSError:
            return ''

    def _emit_done(self, client_id, folder):
        if self._socketio is None:
            return
        try:
            self._socketio.emit('analysis_done', {
                'client_id': client_id,
                'event_name': folder,
            }, room=client_id)
        except Exception as exc:
            logger.debug('[emit] analysis_done 推送失败: %s', exc)
