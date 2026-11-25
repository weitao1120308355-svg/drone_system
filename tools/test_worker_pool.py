"""WorkerPool 集成测试：不启动 Flask,直接验证多进程链路 + 吞吐。

做的事：
  1) 起 N 个 worker 进程,assign 5 路本地视频流；
  2) 收集 worker 回传的 socketio 事件（stream_prepared / new_frame / video_finished）；
  3) 统计吞吐、丢帧、事件完整性；
  4) 校验 stop 命令 -> video_finished 能正常回来。

用法：
  python tools/test_worker_pool.py --streams 5 --workers 2 --per 3
"""
import argparse
import json
import os
import sys
import threading
import time
from collections import defaultdict

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)
os.chdir(PROJECT_ROOT)


class CollectingSink:
    """冒充 socketio：只记录事件,用于验证链路是否通。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.events = defaultdict(int)
        self.frames = defaultdict(int)
        self.images = defaultdict(int)
        self.bytes = defaultdict(int)
        self.prepared = {}
        self.finished = []
        self.last_ts = {}
        self.first_ts = {}
        self.fps_marks = defaultdict(list)
        self.stop_at = {}

    def emit(self, event, data=None, room=None, **kw):
        data = data or {}
        with self.lock:
            self.events[event] += 1
            if event == 'new_frame':
                cid = data.get('client_id')
                self.frames[cid] += 1
                img = data.get('frame') or b''
                if img:
                    self.images[cid] += 1
                    self.bytes[cid] += len(img)
                now = time.time()
                self.first_ts.setdefault(cid, now)
                self.last_ts[cid] = now
            elif event == 'stream_prepared':
                self.prepared[data.get('client_id')] = data
            elif event == 'video_finished':
                self.finished.append(data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--streams', type=int, default=5)
    ap.add_argument('--workers', type=int, default=2)
    ap.add_argument('--per', type=int, default=3)
    ap.add_argument('--model', default=r'model_bin\yolo12l_20261014.engine')
    ap.add_argument('--video', default=r'test_data\test_720p.mp4')
    ap.add_argument('--max-wait', type=float, default=240)
    ap.add_argument('--hold', type=float, default=0, help='跑完后等待多少秒再发 stop（验证收尾链路）')
    ap.add_argument('--ocr', type=int, default=1, help='1=启用 OCR（与线上一致） 0=关闭')
    args = ap.parse_args()

    os.environ['VP_DETECT_MODEL'] = args.model
    os.environ['VP_DETECT_CLASSES'] = '0-10'
    # 与线上一致：worker 会按这个值分摊 cv2/torch 线程数,不设会按单进程算,压测结果会失真
    os.environ['VP_WORKER_PROCS'] = str(args.workers)
    os.environ.setdefault('VP_VIDEO_RESULTS_DIR', 'video_results')

    from vp.runtime.pool import WorkerPool

    sink = CollectingSink()
    t_start = time.time()
    pool = WorkerPool(size=args.workers, streams_per_proc=args.per,
                      socketio_provider=lambda: sink)

    clients = []
    for i in range(args.streams):
        cid = f'pool{i}'
        clients.append(cid)
        pool.start_stream({
            'client_id': cid,
            'rtsp_url': args.video,
            'local_video_path': os.path.join('video_results', f'pool_{cid}.mp4'),
            'task_name': '交安设施巡查变焦-8倍',
            'height_bias': 12,
            'device_id': 'pool',
            'job_id': cid,
            'ocr': bool(args.ocr),
        })
        time.sleep(0.1)

    # 运行中途停掉一路,验证 stop -> video_finished 链路
    stop_ok = False
    stop_target = clients[0]
    time.sleep(12)
    pool.stop_stream(stop_target, stop_target)
    still_running = [c for c in clients if c != stop_target] or [stop_target]

    # 等仍在跑的流全部静默（按时间戳判断,不依赖固定 sleep）
    deadline = time.time() + args.max_wait
    while time.time() < deadline:
        with sink.lock:
            quiet = all(c in sink.last_ts and time.time() - sink.last_ts[c] > 3.0
                        for c in still_running)
        if quiet:
            break
        time.sleep(1.0)

    t_done = time.time()
    total_frames = sum(sink.frames.values())
    # 稳态吞吐：用"首帧到最后一帧"的时间跨度,剔除启动和收尾
    spans = []
    per_client = {}
    for c in still_running:
        f, l = sink.first_ts.get(c), sink.last_ts.get(c)
        if f and l and l > f:
            spans.append(l - f)
            per_client[c] = round(sink.frames[c] / (l - f), 1)
    span = max(spans) if spans else (t_done - t_start)
    wall = span

    t_end = time.time() + 20
    while time.time() < t_end:
        if any(f.get('client_id') == stop_target for f in sink.finished):
            stop_ok = True
            break
        time.sleep(0.3)

    result = {
        'streams': args.streams,
        'workers': args.workers,
        'wall_s': round(wall, 1),
        'throughput_fps': round(total_frames / wall, 1),
        'frames': dict(sink.frames),
        'images': dict(sink.images),
        'bytes': dict(sink.bytes),
        'events': dict(sink.events),
        'prepared': len(sink.prepared),
        'prepared_hls_ok': all(v.get('hls_url') for v in sink.prepared.values()),
        'stop_to_video_finished_ok': bool(stop_ok),
        'per_stream_fps': per_client,
        'startup_s': round(sink.first_ts.get(min(still_running), t_start) - t_start, 1),
        'active_left': pool.active_count(),
    }
    print(json.dumps(result, ensure_ascii=False, indent=2))

    pool.shutdown()


if __name__ == '__main__':
    main()
