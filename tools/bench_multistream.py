"""5 路本地视频并发压测：原样复用线上 VisionModel 的三线程管线。

与线上的差别（每条都写在这里,避免数据被误读）：
  1. 帧源是本地 720p 文件,按 30fps 节奏读（线上是 RTSP 实时流）；
  2. 推流（AsyncStreamEncoder / socketio / HLS）仍是空实现；
  3. 写盘是真实的：真跑 AsyncVideoWriter + 后台编码线程,只是把 fourcc
     从 'avc1'(openh264) 换成 'mp4v'(ffmpeg mpeg4)——本机没装 openh264,
     avc1 打不开,会变成"零成本空写"。两者都是纯软件编码,开销同量级；
  4. OCR 是真实的：真跑 OCR_Processor + PaddleOCR,只在本机 paddle 是
     CPU 版本,device='gpu' 会被降级成 CPU（线上是 GPU 推理）。

用法：
    python tools/bench_multistream.py --duration 180
"""

import argparse
import glob
import logging
import os
import shutil
import sys
import threading
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import cv2
import psutil

import vp.streaming.vision_model as VM
from vp.io.async_writer import AsyncVideoWriter as _RealWriter
from vp.utils.perf_stats import PerfSampler


# ---------------------------------------------------------------- 输出到 stdout
def _stdout_logger(tag):
    lg = logging.getLogger(f"bench.{tag}")
    lg.handlers.clear()
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(message)s"))
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    return lg


# --------------------------------------------------------------- 真实写盘（换编码器）
class BenchVideoWriter(_RealWriter):
    """真写盘,只把 fourcc 换成本机可用的 mp4v。"""

    def __init__(self, filename, fourcc, fps, frame_size, max_queue_size=30):
        os.makedirs(os.path.dirname(filename) or ".", exist_ok=True)
        super().__init__(
            filename,
            cv2.VideoWriter_fourcc(*"mp4v"),
            fps,
            frame_size,
            max_queue_size,
        )


class _NullEncoder:
    """推流保持空实现：本机没有 socketio/前端,硬跑只会测到网络超时。"""

    def __init__(self, *a, **k):
        self.hls_url = ""

    def send_process(self, *a, **k):
        pass

    def stop(self, *a, **k):
        pass

    def close(self, *a, **k):
        pass


VM.AsyncVideoWriter = BenchVideoWriter
VM.AsyncStreamEncoder = _NullEncoder


class _FakeAnalyzer:
    enable = False
    hold_on = False


class FakeService:
    """VisionModel 只用到 active_streams 和 analyzer 两处。"""

    def __init__(self):
        self.active_streams = {}
        self.analyzer = _FakeAnalyzer()

    def register(self, client_id):
        self.active_streams[client_id] = {
            "stop_event": threading.Event(),
            "rtsp_url": "",
            "start_time": time.time(),
            "drone_info": {
                "horizontalSpeed": 3,
                "pitchAngle": -21,
                "gPitch": -45,
                "relativeAltitude": 50,
            },
        }


class BenchSampler(PerfSampler):
    """不启后台线程,由驱动方定时 flush,输出直接打到 stdout。"""

    def __init__(self, tag):
        super().__init__(tag, interval=0, logger_=_stdout_logger(tag))


class GpuMon:
    """读取 GPU 利用率/显存/频率/温度：区分"代码慢"和"GPU 降频了"。"""

    def __init__(self):
        self.ok = False
        try:
            import pynvml

            pynvml.nvmlInit()
            self.h = pynvml.nvmlDeviceGetHandleByIndex(0)
            self.nv = pynvml
            self.ok = True
        except Exception:
            pass

    def read(self):
        if not self.ok:
            return ""
        try:
            nv, h = self.nv, self.h
            util = nv.nvmlDeviceGetUtilizationRates(h)
            mem = nv.nvmlDeviceGetMemoryInfo(h)
            clk = nv.nvmlDeviceGetClockInfo(h, nv.NVML_CLOCK_SM)
            tmp = nv.nvmlDeviceGetTemperature(h, nv.NVML_TEMPERATURE_GPU)
            pwr = nv.nvmlDeviceGetPowerUsage(h) / 1000.0
            return (f"gpu={util.gpu:3d}% mem={mem.used / 2**30:.1f}/{mem.total / 2**30:.1f}GB "
                    f"clk={clk}MHz {tmp}C {pwr:.0f}W")
        except Exception:
            return ""


class PacedVisionModel(VM.VisionModel):
    """把本地文件读成"实时流"：按 30fps 供帧,队列满时丢最旧帧并计数。

    线上 RTSP 分支正是这个行为（frame_queue 满 → get 掉最旧 → put 新帧,
    并 stats.count('drop')）。原实现的本地文件分支是"队列满就不读",
    那样测出来的是吞吐上限而不是实时负载,不能用来判断丢帧。
    """

    def __init__(self, loop_video=True, **kwargs):
        super().__init__(**kwargs)
        self.loop_video = loop_video
        self.stats.close()
        self.stats = BenchSampler(self.client_id)
        # 检测器/跟踪器持的是 __init__ 里那个采样器的引用,这里一并换成 stdout 采样的
        if hasattr(self, "det_processor") and self.det_processor is not None:
            self.det_processor.stats = self.stats
            self.det_processor.tracker_process.stats = self.stats

    def caputure_thread(self):
        interval = 1.0 / (self.fps if self.fps and self.fps > 5 else 30.0)
        frame_idx = 0
        next_t = time.time()
        svc = self.stream_service

        while (
            self.client_id in svc.active_streams
            and not svc.active_streams[self.client_id]["stop_event"].is_set()
        ):
            try:
                now = time.time()
                if now < next_t:
                    time.sleep(min(next_t - now, 0.02))
                    continue

                next_t += interval
                if next_t < time.time() - 0.5:
                    next_t = time.time()

                ret, frame = self.cap.read()
                if not ret:
                    if not self.loop_video:
                        svc.active_streams[self.client_id]["stop_event"].set()
                        break
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    frame_idx = 0
                    continue

                if not self._update_video_size(frame):
                    continue

                data = {"frame": frame, "frame_idx": frame_idx}
                if self.frame_queue.full():
                    _ = self.frame_queue.get()
                    self.stats.count("drop")
                self.frame_queue.put(data)
                frame_idx += 1
                self.stats.gauge("qsize", self.frame_queue.qsize())

            except Exception as exc:
                VM.logger.error("Capture Thread Error: %s", exc)
                time.sleep(0.1)


def prepare_out_dir(out_dir):
    """每个点位只留最后一次推理结果：跑之前把上一次的产物清掉。"""
    os.makedirs(out_dir, exist_ok=True)
    removed = 0
    for path in glob.glob(os.path.join(out_dir, "bench*.mp4")):
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return removed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--videos", default=r"E:/原始视频素材/5点位测试视频_720p")
    ap.add_argument("--out-dir", default=r"E:/原始视频素材/5点位测试视频_result")
    ap.add_argument("--duration", type=float, default=180.0)
    ap.add_argument("--task", default="交安设施巡查变焦-8倍")
    ap.add_argument("--model", default=r"model_bin/yolo12l_20261014.pt")
    ap.add_argument("--streams", type=int, default=0, help="只用前 N 路,0=全部")
    ap.add_argument("--render", default="fast", choices=["fast", "pil"])
    ap.add_argument("--max-draw", type=int, default=10)
    ap.add_argument("--max-label", type=int, default=10)
    ap.add_argument("--no-ocr", action="store_true", help="关掉 OCR（默认开,与线上一致）")
    ap.add_argument("--no-write", action="store_true", help="关掉写盘（默认开,与线上一致）")
    args = ap.parse_args()

    os.environ["VP_PERF_INTERVAL"] = "0"
    os.environ.setdefault("VP_RENDER_BACKEND", args.render)
    os.environ["VP_MAX_DRAW_TARGETS"] = str(args.max_draw)
    os.environ["VP_MAX_LABEL_TARGETS"] = str(args.max_label)
    os.environ["VP_DETECT_MODEL"] = os.path.abspath(args.model)

    files = sorted(
        os.path.join(args.videos, f)
        for f in os.listdir(args.videos)
        if f.lower().endswith((".mp4", ".mov", ".mkv"))
    )
    if not files:
        print(f"没有找到视频: {args.videos}")
        return 1
    if args.streams:
        files = files[: args.streams]

    write_on = not args.no_write
    ocr_on = not args.no_ocr
    removed = prepare_out_dir(args.out_dir) if write_on else 0

    print(f"视频源: {len(files)} 路 @ {os.path.basename(args.videos)}, 时长 {args.duration:.0f}s")
    print(f"模型: {os.path.basename(args.model)} | 渲染 {args.render} | 框 {args.max_draw} / 文字 {args.max_label}")
    print(f"OCR: {'开' if ocr_on else '关'} | 写盘: {'开 -> ' + args.out_dir if write_on else '关'}"
          f"{f' (已清理上次 {removed} 个产物)' if removed else ''}")
    print("-" * 110)

    service = FakeService()
    models = []
    for i, path in enumerate(files):
        cid = f"bench{i}"
        service.register(cid)
        models.append(
            PacedVisionModel(
                source_path=path,
                local_video_path=os.path.join(args.out_dir, f"bench{i}.mp4") if write_on else "",
                client_id=cid,
                task_name=args.task,
                stream_service=service,
                detect=True,
                seg=False,
                pil=True,
                ocr=ocr_on,
                zoom_factor=8,
                height_bias=12,
            )
        )

    threads = []
    for m in models:
        threads.extend(m())

    t0 = time.time()
    next_flush = t0 + 10.0
    proc = psutil.Process()
    gpu = GpuMon()
    psutil.cpu_percent(None)      # 预热,首次调用恒为 0
    proc.cpu_percent(None)
    try:
        while time.time() - t0 < args.duration:
            time.sleep(0.2)
            if time.time() >= next_flush:
                next_flush += 10.0
                for m in models:
                    m.stats.flush()
                # 系统侧负载：区分"管线慢"和"机器被别的进程占用/降频"
                print(
                    f"[sys] {time.time() - t0:5.0f}s | cpu_total={psutil.cpu_percent(None):5.1f}% "
                    f"proc_cpu={proc.cpu_percent(None):6.1f}% "
                    f"rss={proc.memory_info().rss / 2**30:.2f}GB | {gpu.read()}"
                )
    except KeyboardInterrupt:
        pass

    elapsed = time.time() - t0
    print(f"停止采集: {elapsed:.1f}s, 等待各线程把队列里的帧写完 ...")
    for cid in list(service.active_streams):
        service.active_streams[cid]["stop_event"].set()

    for t in threads:
        t.join(timeout=30.0)

    for m in models:
        m.stats.flush()

    if write_on:
        print("-" * 110)
        for i in range(len(files)):
            p = os.path.join(args.out_dir, f"bench{i}.mp4")
            size = os.path.getsize(p) / 1024 / 1024 if os.path.exists(p) else 0
            print(f"  bench{i}.mp4  {size:7.1f} MB")
    print(f"压测结束: {len(files)} 路, 理论输入 {len(files) * 29.97 * elapsed:.0f} 帧")
    return 0


if __name__ == "__main__":
    sys.exit(main())
