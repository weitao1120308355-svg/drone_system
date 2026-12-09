"""后端服务的单元测试（不依赖 GPU、ffmpeg、MediaMTX、算法服务）。

跑法：python -m unittest tests.test_backend -v

覆盖：
- items 字段映射（文档 8.2 表 A）与 txt 行格式（表 B）
- 事件判定：出现次数闸、位置闸、去重（文档 8.4）
- 抓图器帧对齐的两种模式（文档 8.3）
- 算法客户端的状态码 → AlgoError 映射（文档 7.1 第 5 步）
- JobManager 的起流 / running / 停流事件序列（文档 7.1～7.4）
- 事件落盘目录与数据库定位契约（文档 8.5，回填靠 image_path）
"""

import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

_TMP = tempfile.mkdtemp(prefix='backend_test_')
os.environ.setdefault('BE_ALGO_API_KEY', 'testkey')
os.environ['VP_DB_PATH'] = os.path.join(_TMP, 'test.db')
os.environ['VP_LLM_ENABLE'] = 'true'
os.environ['BE_SNAPSHOT_DIR'] = os.path.join(_TMP, 'snapshots')
os.environ['BE_VIDEO_DIR'] = os.path.join(_TMP, 'videos')
os.environ['BE_GRAB_TIMEOUT_S'] = '1'

import numpy as np                                                    # noqa: E402

from backend.config import Settings                                   # noqa: E402
from backend.algo.client import AlgoClient, AlgoError                 # noqa: E402
from backend.capture.grabber import FrameGrabber                      # noqa: E402
from backend.events.judge import EventHit, EventJudge                 # noqa: E402
from backend.events.store import EventStore, build_txt_line           # noqa: E402
from backend.streaming.job import map_items                           # noqa: E402
from backend.streaming.manager import JobManager                      # noqa: E402
from backend.db import init_db                                              # noqa: E402


def backend_settings():
    return Settings.from_env()


def car_item(track_id='5', conf=0.9, center=('960', '540'), velocity=1.0):
    return {
        'id': str(track_id),
        'class_name': 'car',
        'conf': conf,
        'p_location_xy': [center[0], center[1]],
        'p_w': '100',
        'p_h': '50',
        'p_size': '5000',
        'velocity': velocity,
        'plate': None,
        'Pose': None,
        'geo': None,
        'loc': '1',
    }


def wait_until(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


class FakeSocketIO:
    def __init__(self):
        self.events = []

    def emit(self, event, data=None, room=None):
        self.events.append((event, data or {}, room))

    def named(self, event):
        return [payload for name, payload, _ in self.events if name == event]


class FakeAlgo:
    def __init__(self, fail_with=None):
        self.created = []
        self.deleted = []
        self.subscribed = []
        self.telemetry = []
        self.fail_with = fail_with

    def create_stream(self, payload):
        if self.fail_with is not None:
            raise self.fail_with
        self.created.append(payload)
        return {'job_id': payload['job_id'], 'state': 'starting', 'generation': None}

    def get_stream(self, job_id):
        return {'publish': {'rtsp_url': 'rtsp://127.0.0.1:8554/live/%s' % job_id}}

    def delete_stream(self, job_id):
        self.deleted.append(job_id)
        return 200, {'state': 'stopped'}

    def subscribe(self, job_id):
        self.subscribed.append(job_id)

    def unsubscribe(self, job_id):
        pass

    def push_telemetry(self, job_id, payload):
        self.telemetry.append((job_id, payload))
        return True


class FakeAnalysis:
    def __init__(self):
        self.queued = []

    def enqueue(self, client_id):
        self.queued.append(client_id)

    def stop(self):
        pass


class TestItemMapping(unittest.TestCase):

    def test_map_items(self):
        items = [{
            'track_id': 17, 'class_name': 'car', 'conf': 0.87,
            'box': [412.0, 336.0, 168.0, 96.0], 'geo': {'lat': 30.5},
            'velocity': 12.4, 'pose': 'rear', 'plate': 'A12345', 'loc': '1',
        }]
        mapped = map_items(items)
        self.assertEqual(len(mapped), 1)
        item = mapped[0]
        self.assertEqual(item['id'], '17')                  # 必须转字符串
        self.assertEqual(item['p_location_xy'], ['496', '384'])
        self.assertEqual(item['p_w'], '168')
        self.assertEqual(item['p_h'], '96')
        self.assertEqual(item['p_size'], '16128')
        self.assertEqual(item['Pose'], 'rear')               # 旧键首字母大写
        self.assertEqual(item['geo'], {'lat': 30.5})

    def test_null_box_is_skipped(self):
        self.assertEqual(map_items([{'track_id': 1, 'box': None}]), [])

    def test_txt_line(self):
        line = build_txt_line(map_items([{
            'track_id': 17, 'class_name': 'car', 'conf': 0.8712,
            'box': [412.0, 336.0, 168.0, 96.0],
        }]))
        self.assertEqual(
            line,
            'car id=17 conf=0.87 pixel_location_XY:[496, 384] pixel_Width:168 pixel_Height:96 |')


class TestEventJudge(unittest.TestCase):

    def test_class_match_after_stable_frames_and_dedupe(self):
        judge = EventJudge('s1', 1920, 1080)
        items = [car_item()]
        hits = []
        for frame_id in range(10):
            hits.extend(judge.feed(frame_id, items))
        self.assertEqual([hit.event_type for hit in hits], ['class_match'])
        self.assertEqual(hits[0].frame_id, 4)               # 第 5 帧才够 id_stable_frames
        self.assertTrue(hits[0].event_name.startswith('itemsID_5-'))
        self.assertTrue(hits[0].event_name.endswith('-car'))

    def test_position_gate(self):
        judge = EventJudge('s2', 1920, 1080)
        items = [car_item(center=('50', '540'))]            # x < 0.1*1920
        hits = []
        for frame_id in range(10):
            hits.extend(judge.feed(frame_id, items))
        self.assertEqual(hits, [])

    def test_conf_gate(self):
        judge = EventJudge('s3', 1920, 1080)
        items = [car_item(conf=0.1)]
        hits = []
        for frame_id in range(10):
            hits.extend(judge.feed(frame_id, items))
        self.assertEqual(hits, [])

    def test_disabled_judge_emits_nothing(self):
        judge = EventJudge('s4', enable=False)
        for frame_id in range(10):
            self.assertEqual(judge.feed(frame_id, [car_item()]), [])

    def test_reset_clears_counters(self):
        judge = EventJudge('s5', 1920, 1080)
        for frame_id in range(4):
            judge.feed(frame_id, [car_item()])
        judge.reset()
        self.assertEqual(judge.frame_counter, 0)
        self.assertEqual(judge.id_frame_counts, {})


class TestFrameAlignment(unittest.TestCase):

    @staticmethod
    def _frame():
        return np.zeros((4, 4, 3), dtype=np.uint8)

    def test_pts_mode_when_pts_matches(self):
        grabber = FrameGrabber('rtsp://fake', fps=30, buffer_frames=64,
                               last_frame_id=lambda: 100, name='t')
        grabber.width, grabber.height = 4, 4
        for k in range(25):
            grabber._pts.append(int(round((100 + k) * 1_000_000 / 30)))
            grabber._classify(self._frame())
        self.assertTrue(grabber.pts_mode)
        ids = [frame_id for frame_id, _ in grabber._buffer]
        self.assertEqual(ids[:5], [100, 101, 102, 103, 104])
        self.assertEqual(ids[-1], 124)

    def test_counter_mode_when_pts_mismatch(self):
        grabber = FrameGrabber('rtsp://fake', fps=30, buffer_frames=64,
                               last_frame_id=lambda: 500, name='t')
        grabber.width, grabber.height = 4, 4
        for k in range(25):
            grabber._pts.append(int(round(k * 1_000_000 / 30)))   # 从 0 开始，说明后端已跑到 500
            grabber._classify(self._frame())
        self.assertFalse(grabber.pts_mode)
        # 校准期间按 pts 标的号作废并清空，之后从 L+k 重新开始（第 21 帧 = 500+20）
        ids = [frame_id for frame_id, _ in grabber._buffer]
        self.assertEqual(ids, [519, 520, 521, 522, 523, 524])

    def test_wait_and_take_returns_none_for_missing(self):
        grabber = FrameGrabber('rtsp://fake', fps=30, buffer_frames=8,
                               last_frame_id=lambda: 0, name='t')
        grabber.width, grabber.height = 4, 4
        grabber._pts.append(0)
        grabber._classify(self._frame())
        taken = grabber.wait_and_take([0, 99], timeout_s=0.1)
        self.assertIsNotNone(taken[0])
        self.assertIsNone(taken[99])

    def test_reset_restarts_alignment(self):
        grabber = FrameGrabber('rtsp://fake', fps=30, buffer_frames=64,
                               last_frame_id=lambda: 0, name='t')
        grabber.width, grabber.height = 4, 4
        for k in range(24):
            grabber._pts.append(int(round(k * 1_000_000 / 30)))
            grabber._classify(self._frame())
        self.assertTrue(grabber.pts_mode)

        grabber.reset()                                     # 算法侧 ffmpeg 重启，帧号归零
        for k in range(3):
            grabber._pts.append(int(round(k * 1_000_000 / 30)))
            grabber._classify(self._frame())
        self.assertEqual([fid for fid, _ in grabber._buffer], [0, 1, 2])

    def test_clear_empties_buffer(self):
        grabber = FrameGrabber('rtsp://fake', fps=30, buffer_frames=8,
                               last_frame_id=lambda: 0, name='t')
        grabber.width, grabber.height = 4, 4
        grabber._pts.append(0)
        grabber._classify(self._frame())
        grabber.clear()
        self.assertEqual(len(grabber._buffer), 0)


class TestAlgoClientErrors(unittest.TestCase):

    def _client(self, handler):
        import httpx

        client = AlgoClient(backend_settings())
        client._http.close()
        client._http = httpx.Client(
            base_url=client._base,
            headers={'X-API-Key': client._key},
            transport=httpx.MockTransport(handler),
        )
        return client

    def test_success(self):
        def handler(request):
            import httpx

            return httpx.Response(202, json={'job_id': 'j1', 'state': 'starting'})

        body = self._client(handler).create_stream({'job_id': 'j1', 'rtsp_url': 'x'})
        self.assertEqual(body['state'], 'starting')

    def test_no_capacity(self):
        def handler(request):
            import httpx

            return httpx.Response(429, json={'code': 'NO_CAPACITY', 'message': '满了'})

        with self.assertRaises(AlgoError) as ctx:
            self._client(handler).create_stream({'job_id': 'j1', 'rtsp_url': 'x'})
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(ctx.exception.code, 'NO_CAPACITY')

    def test_unreachable(self):
        import httpx

        def handler(request):
            raise httpx.ConnectError('refused', request=request)

        with self.assertRaises(AlgoError) as ctx:
            self._client(handler).create_stream({'job_id': 'j1', 'rtsp_url': 'x'})
        self.assertEqual(ctx.exception.status, 0)

    def test_get_stream_404_is_none(self):
        def handler(request):
            import httpx

            return httpx.Response(404, json={'code': 'JOB_NOT_FOUND', 'message': '没有'})

        self.assertIsNone(self._client(handler).get_stream('missing'))


class TestJobManagerFlow(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        init_db()

    def _manager(self, algo=None):
        settings = backend_settings()
        socketio = FakeSocketIO()
        algo = algo or FakeAlgo()
        analysis = FakeAnalysis()
        jobs = JobManager(settings, socketio, algo, analysis)
        # 不真的拉流/录像，只看事件序列
        jobs._wait_hls = lambda url, timeout_s=0: True
        jobs._start_grabber = lambda job: None
        jobs._start_recorder = lambda job: None
        return jobs, socketio, algo, analysis

    def test_start_running_stop(self):
        jobs, socketio, algo, analysis = self._manager()
        jobs.start('sid-test-1', {'rtsp_url': 'rtsp://fake/1', 'wayName': '交安设施巡查变焦-8倍',
                                  'jobId': 'RES2'})

        started = socketio.named('stream_started')
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0]['client_id'], 'sid-test-1')
        self.assertEqual(len(started[0]['started_at']), 26)     # %Y-%m-%d_%H-%M-%S-%f

        self.assertEqual(len(algo.created), 1)
        payload = algo.created[0]
        self.assertEqual(payload['zoom_factor'], 8)             # 从任务名解析
        self.assertEqual(payload['stream_key'], payload['job_id'])
        self.assertTrue(payload['job_id'].startswith('sid-test-1-'))
        self.assertEqual(algo.subscribed, [payload['job_id']])

        job_id = payload['job_id']
        jobs.on_algo_state(job_id, 'running', {'generation': 'gen-1'})
        self.assertTrue(wait_until(lambda: len(socketio.named('stream_prepared')) == 1))
        prepared = socketio.named('stream_prepared')[0]
        self.assertIn('/live/%s/index.m3u8' % job_id, prepared['hls_url'])
        self.assertEqual(prepared['job_id'], job_id)

        # 同一个 generation 重发 running：不能再发一次 stream_prepared
        jobs.on_algo_state(job_id, 'running', {'generation': 'gen-1'})
        time.sleep(0.2)
        self.assertEqual(len(socketio.named('stream_prepared')), 1)

        jobs.stop('sid-test-1', {'jobId': 'RES2'})
        self.assertEqual(socketio.named('stream_stopping')[0]['client_id'], 'sid-test-1')
        self.assertEqual(len(socketio.named('video_finished')), 1)
        finished = socketio.named('video_finished')[0]
        self.assertEqual(finished['job_id'], 'RES2')            # 前端传的 jobId
        self.assertEqual(finished['device_id'], '001')
        self.assertIsNone(jobs.get('sid-test-1'))
        self.assertEqual(analysis.queued, ['sid-test-1'])

    def test_stop_without_stream_answers_finished(self):
        jobs, socketio, _, _ = self._manager()
        jobs.stop('sid-empty', None)
        self.assertEqual(len(socketio.named('video_finished')), 1)

    def test_capacity_error_maps_to_message(self):
        algo = FakeAlgo(fail_with=AlgoError(503, 'NO_CAPACITY', 'no vram'))
        jobs, socketio, _, _ = self._manager(algo)
        jobs.start('sid-test-2', {'rtsp_url': 'rtsp://fake/2'})
        errors = socketio.named('stream_error')
        self.assertEqual(len(errors), 1)
        self.assertEqual(errors[0]['error'], '显存不足，请先停止部分流后重试')
        self.assertIsNone(jobs.get('sid-test-2'))

    def test_unreachable_maps_to_message(self):
        algo = FakeAlgo(fail_with=AlgoError(0, 'UNREACHABLE', 'refused'))
        jobs, socketio, _, _ = self._manager(algo)
        jobs.start('sid-test-3', {'rtsp_url': 'rtsp://fake/3'})
        self.assertEqual(socketio.named('stream_error')[0]['error'], '算法服务不可用')

    def test_failed_state_reports_reason(self):
        jobs, socketio, algo, analysis = self._manager()
        jobs.start('sid-test-4', {'rtsp_url': 'rtsp://fake/4'})
        job_id = algo.created[0]['job_id']
        jobs.on_algo_state(job_id, 'failed', {'reason': 'worker_crashed'})
        self.assertTrue(wait_until(lambda: len(socketio.named('video_finished')) == 1))
        error = socketio.named('stream_error')[0]['error']
        self.assertIn('worker_crashed', error)

    def test_drone_info_forwards_telemetry(self):
        jobs, socketio, algo, _ = self._manager()
        jobs.start('sid-test-5', {'rtsp_url': 'rtsp://fake/5'})
        job = jobs.get('sid-test-5')
        job.state = 'running'
        jobs.drone_info('sid-test-5', {'lat': 30.5, 'lon': 114.3, 'heading': 90,
                                       'lat_raw': 'bad', 'flag': True})
        self.assertEqual(len(socketio.named('drone_position')), 1)
        forwarded = algo.telemetry[0][1]
        self.assertEqual(forwarded['lat'], 30.5)
        self.assertNotIn('lat_raw', forwarded)
        self.assertNotIn('flag', forwarded)                     # bool 无效


class TestEventStore(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        init_db()

    def test_save_creates_files_and_row(self):
        settings = backend_settings()
        store = EventStore(settings, None, 'sess-store')
        hit = EventHit(event_name='itemsID_9-2026-12-03_10-00-00-000001-car',
                       item_id='9', class_name='car', event_type='class_match',
                       frame_id=42, triggered_at=__import__('datetime').datetime.now(),
                       item_info={'id': '9', 'class_name': 'car', 'conf': 0.9,
                                  'p_w': '100', 'p_h': '50', 'velocity': 0.4,
                                  'Pose': None, 'plate': None, 'geo': None})
        frames = [(42, np.zeros((40, 60, 3), dtype=np.uint8)),
                  (47, np.zeros((40, 60, 3), dtype=np.uint8))]
        ok = store.save(hit, frames, lambda fid: 'car id=9 fid=%s' % fid)
        self.assertTrue(ok)

        event_dir = os.path.join(settings.snapshot_path('sess-store'), hit.event_name)
        self.assertTrue(os.path.exists(os.path.join(event_dir, '1.jpg')))
        self.assertTrue(os.path.exists(os.path.join(event_dir, '2.jpg')))
        self.assertFalse(os.path.exists(os.path.join(event_dir, '3.jpg')))

        with open(os.path.join(event_dir, '%s.txt' % hit.event_name), encoding='utf-8') as h:
            lines = h.read().strip().splitlines()
        self.assertEqual(lines, ['car id=9 fid=42', 'car id=9 fid=47'])
        self.assertEqual(store.frame_id_of('sess-store', hit.event_name), 42)

        # 回填依赖 image_path 的固定格式：snapshots/{sid}/{folder}/1.jpg
        from backend.db.repo import update_event_analysis

        self.assertTrue(update_event_analysis('sess-store', hit.event_name,
                                              is_real=True, severity='高',
                                              analyze_result='- 判定：真实'))

    def test_no_frames_drops_event(self):
        settings = backend_settings()
        store = EventStore(settings, None, 'sess-store-2')
        hit = EventHit(event_name='itemsID_1-2026-12-03_10-00-00-000002-car',
                       item_id='1', class_name='car', event_type='class_match',
                       frame_id=1, triggered_at=__import__('datetime').datetime.now(),
                       item_info={'id': '1', 'class_name': 'car', 'conf': 0.9})
        self.assertFalse(store.save(hit, [], lambda fid: ''))


if __name__ == '__main__':
    unittest.main(verbosity=2)
