"""
VisionModel - 视觉模型主管道
负责视频流读取、检测/分割/OCR 推理、后处理、标注、异步发送/存储
"""

import math
import os
import queue
import random
import threading
import time
from collections import defaultdict

os.environ.setdefault(
    "OPENCV_FFMPEG_CAPTURE_OPTIONS",
    "rtsp_transport;tcp|stimeout;5000000|max_delay;500000",
)

import cv2
import numpy as np
import torch
from ultralytics.data.augment import LetterBox
from ultralytics.utils.plotting import Annotator, colors

from vp.io import AsyncVideoWriter, AsyncFrameEncoder, M_Annotator, AsyncStreamEncoder, FastAnnotator
from vp.logging_config import setup_logger
logger = setup_logger()

# 早点把 cv2/torch 并行度定下来：OCR(paddle) 初始化会把 OMP 线程数改成 1,
# 若不显式设置,letterbox/resize/绘制会退化成单线程（实测吞吐掉一半）。
from vp.utils.runtime_tuning import apply_thread_tuning  # noqa: E402
apply_thread_tuning('vision_model 加载')

# RTSP 解码后端: "cv2" (默认) 或 "pyav"。只对 rtsp:// 源生效,mp4 等文件永远用 cv2。
_RTSP_BACKEND = os.environ.get("VP_RTSP_BACKEND", "cv2").strip().lower()

# 在模块加载时确定 PyAV 是否可用 —— 只做一次。
# 一旦确定可用,后续所有 rtsp 重连都留在 PyAV 后端;确定不可用则永久降级到 cv2。
# 运行中不做 backend 切换,避免用户从日志里看不出到底谁在解码。
_PYAV_AVAILABLE = False
if _RTSP_BACKEND == "pyav":
    import importlib.util
    if importlib.util.find_spec("av") is None:
        logger.error("VP_RTSP_BACKEND=pyav 但未安装 av 包, 永久降级到 cv2 (请执行 `pip install av`)")
    else:
        _PYAV_AVAILABLE = True

logger.info(
    "视频解码后端配置: VP_RTSP_BACKEND=%s, PyAV 可用=%s",
    _RTSP_BACKEND,
    _PYAV_AVAILABLE,
)


def _open_capture(source_path):
    """按标志位选择 cv2 或 PyAV 打开视频源。文件类源强制走 cv2。

    注意: 只在 PyAV 模块可用时才返回 PyAVCapture (即使打开当前失败),
    避免运行时一次瞬时打开失败就静默降级到 cv2。
    """
    use_pyav = (
        _PYAV_AVAILABLE
        and isinstance(source_path, str)
    )
    if use_pyav:
        from vp.streaming.pyav_capture import PyAVCapture
        cap = PyAVCapture(source_path)
        if cap.isOpened():
            logger.info("使用 PyAV 后端解码: %s", source_path)
        else:
            logger.error("PyAV 打开源失败 (但仍留在 PyAV 后端等重连): %s", source_path)
        # 未打开成功也直接返回, 让上层 isOpened() 判断走重连流程 —— 保持后端一致
        return cap
    logger.info("使用 cv2 后端解码: %s", source_path)
    return cv2.VideoCapture(source_path)
from vp.processors import (
    Detect_Processor,
    Segment_Processor,
    OCR_Processor,
    SnapshotReasoner,
)
from vp.utils import RollingAverage, f2w_matrix, location_judge, velocity_caculate

# from vp.utils.coord_velocity_experiment import (
#     calculate_velocity,
#     get_box_ground_point,
#     pixel_to_world,
# )

#大疆无人机专用
from vp.utils.coord_transform_m4td import (
    calculate_velocity,
    get_box_ground_point,
    pixel_to_world,
)


def _env_int(name, default):
    """读整数环境变量；未设置/空串/非法值时用默认值,避免现场配置写错导致启动失败。"""
    raw = os.getenv(name)
    if raw is None or raw.strip() == '':
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        logger.warning("环境变量 %s=%r 不是整数, 使用默认值 %s", name, raw, default)
        return int(default)


def _env_float(name, default):
    raw = os.getenv(name)
    if raw is None or raw.strip() == '':
        return float(default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        logger.warning("环境变量 %s=%r 不是数字, 使用默认值 %s", name, raw, default)
        return float(default)


class _DropCounter:
    """
    丢弃计数 + 限流告警。

    原来队列满时是静默丢帧：现场只能看到'视频跳帧',看不到丢在哪一段、丢了多少。
    这里把丢弃点计数并按 warn_interval 限流打日志,5 路并发排查时能直接定位瓶颈环节。
    """

    def __init__(self, name, warn_interval=5.0):
        self.name = name
        self.warn_interval = warn_interval
        self.count = 0
        self._last_warn = time.time()

    def hit(self, n=1):
        self.count += n
        now = time.time()
        if now - self._last_warn > self.warn_interval:
            self._last_warn = now
            logger.warning("[%s] 累计丢弃 %d 帧: 下游处理速度跟不上输入（队列已满）",
                           self.name, self.count)


class VisionModel:
    # 只画框、不画文字的类别：cls 5/6(汽车/卡车) 按产品要求只显示框。
    # 标线异常(cls 10) 已恢复正常的框 + 文字绘制。
    NO_TEXT_CLASSES = (5, 6)

    def __init__(
        self,
        source_path,
        local_video_path,
        client_id,
        task_name,
        stream_service,  # 传入 stream_service 避免循环导入
        detect=True,
        seg=True,
        fps=30,
        max_queue_size=30 * 10,
        pil=True,
        ocr=False,
        zoom_factor=8,
        height_bias=12,
        img_root="img_for_analyze",
        device_id="001",
        job_id=None,          # 新增（测试服务器对接）：本次任务的 job 编号,来自启动请求的 jobId
        max_draw_targets=10,   # 画面上最多绘制多少个目标框,超出的目标只统计不绘制
        max_label_targets=10,   # 其中最多给多少个目标画文字标牌（框照画,只是不带文字）
        # ---- 算法服务用：默认值保持旧单体的行为 ----
        enable_snapshot=True,      # False 时不判断事件、不截图、不入库
        enable_local_video=True,   # False 时不写本地 mp4
        stream_key=None,           # 推流路径；None 时退化为 live/{client_id}/{device_id}
        encode_fps=None,           # 编码帧率；None 时用视频源 fps
    ):
        self.img_root = img_root
        self.img_dir = os.path.join(self.img_root, client_id)
        self.device_id = device_id
        self.enable_snapshot = bool(enable_snapshot)
        self.enable_local_video = bool(enable_local_video)
        self.stream_key = stream_key
        self.encode_fps = encode_fps
        self.job_id = job_id  # 新增（测试服务器对接）：本次任务的 job 编号

        # 绘制预算：框额度与文字额度分开,可用环境变量在部署现场调,不用改代码
        self.max_draw_targets = _env_int("VP_MAX_DRAW_TARGETS", max_draw_targets)
        self.max_label_targets = _env_int("VP_MAX_LABEL_TARGETS", max_label_targets)

        # 绘制后端: "fast"(默认, cv2 + sprite 缓存) 或 "pil"(原 PIL 全帧路径, 出问题时可回退)
        # 注意: 部署脚本 .ps1 未纳入 git, 所以这里的默认值必须是 fast, 不能依赖脚本设置。
        self.render_backend = os.getenv("VP_RENDER_BACKEND", "fast").strip().lower()
        if self.render_backend not in ("fast", "pil"):
            logger.warning("未知的 VP_RENDER_BACKEND=%r, 回落到 fast", self.render_backend)
            self.render_backend = "fast"
        self.fast_annotator = None
        logger.info(
            "绘制后端: %s, 框额度: %d, 文字额度: %d",
            self.render_backend,
            self.max_draw_targets,
            self.max_label_targets,
        )
        if detect:
            self.det_processor = Detect_Processor()
        else:
            self.detect_mode = None

        if seg:
            self.seg_processor = Segment_Processor()
        else:
            self.seg_processor = None

        if ocr:
            self.ocr_processor = OCR_Processor()
        else:
            self.ocr_processor = None

        self.save_count = 1
        self.task_name = task_name
        self.zoom_factor = zoom_factor
        self.height_bias = height_bias
        self.avg_speed = 0
        self.local_video_path = local_video_path
        self.pil = pil

        self.fps_monitor = RollingAverage(fps)


        self.source_path = source_path
        self.client_id = client_id
        self.stream_service = stream_service  # 传入的 stream_service 引用

        self.max_queue_size = max_queue_size
        self.result_queue = queue.Queue(maxsize=max_queue_size)
        self.track_result_queue = queue.Queue(maxsize=max_queue_size)
        self.seg_result_queue = queue.Queue(maxsize=max_queue_size)
        self.frame_queue = queue.Queue(maxsize=max_queue_size // 3)

        # 丢帧可视性：分别统计'输入来不及处理'和'推理结果来不及后处理'两处丢弃
        self.frame_drop = _DropCounter('frame_queue/' + client_id)
        self.result_drop = _DropCounter('result_queue/' + client_id)

        self.cap = _open_capture(self.source_path)
        self._set_capture_buffer_size()


        self.fps = self.cap.get(cv2.CAP_PROP_FPS)
        if self.fps < 5:
            self.fps = fps
            logger.warning("视频源 FPS 过低, 使用默认值: %.2f", self.fps)


        # self.video_width = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        # self.video_height = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        w = int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        h = int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        self.video_width = w if w > 0 else 1920
        self.video_height = h if h > 0 else 1080

        fourcc = cv2.VideoWriter_fourcc(*'avc1')
        write_fps = self._get_mapping_fps()
        # 算法服务不写本地视频（不录像），enable_local_video=False 时完全不构造写盘器
        if self.enable_local_video and local_video_path:
            self.async_writer = AsyncVideoWriter(
                local_video_path,
                fourcc,
                write_fps,
                (self.video_width, self.video_height),
                max_queue_size=1000,
            )
        else:
            self.async_writer = None

        self.async_encoder = AsyncStreamEncoder(
            client_id,
            self.stream_service,
            60,
            mode=self.source_path[:4],
            fps=self.encode_fps or self.fps,
            device_id=self.device_id,
            job_id=self.job_id,  # 新增（测试服务器对接）
            stream_key=self.stream_key,
        )

        # LLM 未使能时事件截图整体关闭：不判断事件、不生成快照
        # 算法服务：enable_snapshot=False，整块事件判定/截图/入库都不参与
        analyzer = getattr(self.stream_service, "analyzer", None)
        snapshot_enable = bool(analyzer.enable) if analyzer is not None else False
        if self.enable_snapshot:
            self.snapshoter = SnapshotReasoner(
                save_dir="snapshots",
                video_width=self.video_width,
                video_height=self.video_height,
                client_id=client_id,
                enable=snapshot_enable,
                socketio=getattr(self.stream_service, '_socketio', None),
            )
        else:
            self.snapshoter = None

        self.world_xyt_history = defaultdict(list)
        self.pixel_xy_history = defaultdict(list)
        self.frame_storage_num = 20
        self.max_history_age = 30.0
        self.last_valid_speed = {}
        self.direction_edge_margin = 0.2  # 距离边缘超过此比例才算安全
        self.min_direction_frames = 3  # 用于判断方向的最少帧数
        self.gc_interval = 10.0
        self.max_reasonable_speed_km_h = 150.0  # 速度上限，超过视为计算异常（近地平线抖动/云台运动/ID切换），丢弃不更新
        self.min_speed_time_span = 0.4  # 计算速度所需的最小时间跨度（秒），跨度不足时映射噪声被 1/Δt 放大，本次不计算

        self.simu_debug = False  # 是否启用模拟数据调试模式
        self.fake_items_count = 0
        self.items_info = []
        self.fake_items_send_times = 0

        self.occupy_history = {}
        self.class_count = defaultdict(int)
        self.items_set = set()
        self.item_save = set()

        self.first_process = True

    def _set_capture_buffer_size(self):
        try:
            self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        except Exception:
            pass

    def __call__(self):
        threads = []
        for target in [
            self.caputure_thread,
            self.model_infer_thread,
            self.post_process_thread,
        ]:
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            threads.append(thread)

        # for thread in threads:
        #     thread.join()

        logger.info("捕获线程/推理线程/后处理线程正常启动: %s", self.client_id)
        return threads

    def caputure_thread(self):
        fps = self.cap.get(cv2.CAP_PROP_FPS) + 5
        frame_idx = 0

        while (
            self.client_id in self.stream_service.active_streams
            and not self.stream_service.active_streams[self.client_id]['stop_event'].is_set()
        ):
            try:
                read_start = time.time()
                if self.source_path[:4] != 'rtsp':
                    if not self.frame_queue.full():
                        ret, frame = self.cap.read()
                        if not ret:
                            self.stream_service.active_streams[self.client_id]['stop_event'].set()
                            break

                        #判断尺寸是否正常 并且完成更新
                        if not self._update_video_size(frame):
                            frame_idx += 1    
                            continue

                        frame_data = {'frame': frame, 'frame_idx': frame_idx}
                        self.frame_queue.put(frame_data)
                        frame_idx += 1
                    else:
                        time.sleep(0.016)
                        continue
                else:
                    if self.cap is None:
                        self.cap = _open_capture(self.source_path)
                        if not self.cap.isOpened():
                            self.cap = None
                            logger.error("RTSP链接重建失败")
                        else:
                            self._set_capture_buffer_size()
                        time.sleep(1)
                        continue

                    ret, frame = self.cap.read()
                    if not ret:
                        logger.error("RTSP读取失败, 释放并尝试重建连接")
                        self.cap.release()
                        self.cap = None
                        time.sleep(1)
                        continue

                    #判断尺寸是否正常 并且完成更新
                    if not self._update_video_size(frame):
                        frame_idx += 1    
                        continue

                    frame_data = {'frame': frame, 'frame_idx': frame_idx}
                    if not self.frame_queue.full():
                        self.frame_queue.put(frame_data)
                    else:
                        # 处理速度跟不上码流：丢最旧的帧,保证画面尽量接近实时
                        _ = self.frame_queue.get()
                        self.frame_queue.put(frame_data)
                        self.frame_drop.hit()
                    frame_idx += 1

                logger.debug(
                    "capture thread: %.2f ms, queue size: %d, client_id: %s",
                    (time.time() - read_start) * 1000,
                    self.frame_queue.qsize(),
                    self.client_id,
                )

            except Exception as e:
                logger.error("Capture Thread Error: %s", e)
                time.sleep(0.1)




    def _update_video_size(self, frame) -> bool:
        """帧有效时更新 self.video_width / self.video_height，返回是否更新成功"""
        if frame is None or getattr(frame, "ndim", 0) < 2:
            return False

        h, w = frame.shape[:2]
        if w <= 0 or h <= 0:
            return False

        # 只在尺寸变化时才赋值并打日志
        if w != self.video_width or h != self.video_height:
            if self.video_width and self.video_height:
                logger.info(
                    "视频分辨率变化: %sx%s -> %sx%s, client_id: %s",
                    self.video_width, self.video_height, w, h, self.client_id,
                )
            self.video_width = w
            self.video_height = h
        return True




    def collect_batch(self):
        batch = []
        self.batch_size = 8
        # 攒批超时：原来固定 10 秒,一旦某路码流变慢,帧会在队列里压 10 秒然后整批丢掉；
        # 现在超时后返回不满的批（由调用方补齐再推理）,帧不会凭空消失。
        deadline = time.time() + _env_float('VP_BATCH_WAIT', 0.5)
        while len(batch) < self.batch_size:
            if (
                self.client_id not in self.stream_service.active_streams
                or self.stream_service.active_streams[self.client_id]['stop_event'].is_set()
            ):
                break
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            try:
                frame_data = self.frame_queue.get(timeout=min(remaining, 0.5))  #超时报Empty异常
                batch.append(frame_data)
            except queue.Empty:
                continue
        return batch



    def process_batch(self, batch_data, valid_count=None):
        if not batch_data:
            return

        frames = [data['frame'] for data in batch_data]
        metadata_list = [{'frame_idx': data['frame_idx']} for data in batch_data]

        infer_start = time.time()
        results = self.det_processor(frames)
        if results is None:
            return
        # 末尾凑不满一批时用重复帧补齐（固定 batch 的 engine 不能变 batch）,
        # 这里把补齐出来的结果丢掉,避免把重复帧写进输出视频
        if valid_count is not None:
            results = results[:valid_count]
            metadata_list = metadata_list[:valid_count]

        infer_dur = (time.time() - infer_start + 0.0001)
        cur_infer_fps = 1 / infer_dur * len(frames)
        logger.debug("batch size: %d, infer fps: %.2f", self.batch_size, cur_infer_fps)
        logger.debug("infer queue size: %d, infer duration: %.2f", self.result_queue.qsize(), infer_dur)

        for i, (result, metadata) in enumerate(zip(results, metadata_list)):
            frame_idx = metadata['frame_idx']
            result_data = {'result': result, 'frame_idx': frame_idx}
            if not self.result_queue.full():
                self.result_queue.put(result_data)
            else:
                self.result_queue.get()
                self.result_queue.put(result_data)
                self.result_drop.hit()

    def model_infer_thread(self):
        logger.debug("进入推理子线程")
        while (
            self.client_id in self.stream_service.active_streams
            and not self.stream_service.active_streams[self.client_id]['stop_event'].is_set()
        ):
            try:
                batch = self.collect_batch()
                if not batch:
                    time.sleep(0.016)
                    continue
                valid_count = len(batch)
                if valid_count < self.batch_size:
                    # 整批丢掉会直接损失最多 7 帧（流结束时必然发生）,
                    # 这里用最后一帧补齐再推理,只丢补齐出来的重复结果
                    batch = batch + [batch[-1]] * (self.batch_size - valid_count)
                self.process_batch(batch, valid_count=valid_count)
            except Exception as e:
                logger.error("Model Infer Thread Error: %s", e)
                time.sleep(0.1)

    def post_process_thread(self):
        logger.debug("进入后处理线程")
        self.last_update_time_dict = {}
        last_update_time = time.time()
        total_post_process_frame = 0
        post_process_loops = 0
        last_gc_time = time.time()

        while (
            self.client_id in self.stream_service.active_streams
            and not self.stream_service.active_streams[self.client_id]['stop_event'].is_set()
        ):
        
            try:
                if not self.result_queue.empty():
                    t_start = time.time()
                    result_data = self.result_queue.get()
                    results = result_data['result']
                    frame_idx = result_data['frame_idx']

                    # 本地 mock 遥测：按 frame_idx 推进轨迹、刷新 drone_info；未启用时无副作用
                    try:
                        from vp.locate import mock_telemetry as _mock_tel
                        _mock_tel.update_frame(self.stream_service, self.client_id, frame_idx)  #更新位置信息
                    except Exception as e:
                        logger.debug("mock 遥测逐帧刷新跳过: %s", e)

                    frame = results.orig_img

                    if post_process_loops == 0:
                        self.class_name = results.names

                    seg_results = None

                    if seg_results is not None and seg_results.masks is not None:
                        seg_start = time.time()
                        occupied_list = location_judge(
                            seg_results, results.boxes.xywh.cpu().numpy()
                        )
                        seg_dur = (time.time() - seg_start) * 1e3
                        logger.debug("seg processing: %.2f ms", seg_dur)
                    else:
                        occupied_list = None

                    self.avg_speed = 0
                    if results is not None and results.boxes and results.boxes.is_track:
                        result_process_start = time.time()
                        items_info, items_info_txt_list = self.result_process(
                            results.boxes.xywh.cpu().numpy(),
                            results.boxes.id.int().cpu().numpy(),
                            results.boxes.cls.int().cpu().tolist(),
                            results.boxes.conf.cpu().numpy(),
                            results.orig_img,
                            frame_idx,
                            results.names,
                            occupied_list,
                            pil=self.pil,
                            frame=frame,
                        )
                        result_process_dur = (time.time() - result_process_start) * 1e3
                        logger.debug("result process: %.2f ms", result_process_dur)

                        disp_start = time.time()
                        processed_frame = self.result_disp(
                            seg_results=seg_results,
                            detect_results=results,
                            frame=frame,
                            info_txt_list=items_info_txt_list,
                            font_size=16,
                            line_width=2,
                            show_seg=False,
                            show_detect=self.det_processor.show_det,
                            track_disp=True,
                            pil=self.pil,
                        )

                        # LLM 未使能时不生成事件,直接跳过截图入队
                        if self.snapshoter is not None and self.snapshoter.enable:
                            self.snapshoter.enqueue_frame(
                                items_info,
                                items_info_txt_list,
                                processed_frame,
                            )

                        disp_dur = (time.time() - disp_start) * 1e3
                        logger.debug("display render: %.2f ms", disp_dur)

                    else:
                        items_info = []
                        items_info_txt_list = []
                        processed_frame = frame

                    if self.simu_debug:
                        items_info = self._get_fake_items_info(30)

                    if self.async_writer is not None:
                        video_write_start = time.time()
                        self.async_writer.write_frame(processed_frame)
                        video_write_dur = (time.time() - video_write_start) * 1e3
                        logger.debug("video write: %.2f ms", video_write_dur)

                    post_process_fps = 1 / ((time.time() + 0.001) - last_update_time)
                    total_post_process_frame += post_process_fps
                    post_process_loops += 1

                    if self.client_id in self.stream_service.active_streams:
                        speed = self.stream_service.active_streams[self.client_id]['drone_info'][
                            'horizontalSpeed'
                        ]
                    else:
                        speed = 0

                    encoder_start = time.time()
                    self.async_encoder.send_process(
                        speed, self.avg_speed, processed_frame, items_info
                    )
                    encoder_dur = (time.time() - encoder_start) * 1e3
                    logger.debug("encoder: %.2f ms", encoder_dur)

                    self._del_past_track(last_gc_time)
                    last_gc_time = time.time()
                    last_update_time = time.time()

                    post_total_dur = (time.time() - t_start) * 1e3
                    logger.debug(
                        "postprocess total: %.2f ms, client_id: %s",
                        post_total_dur,
                        self.client_id,
                    )

                else:
                    time.sleep(0.016)

            except Exception as e:
                logger.error("Post Process Thread Error: %s", e)
                time.sleep(0.1)

        # 线程退出前, 停止异步写入和编码器
        if getattr(self, 'async_writer', None) is not None:
            self.async_writer.stop()
        if hasattr(self, 'async_encoder'):
            self.async_encoder.stop()
        if getattr(self, 'snapshoter', None) is not None:
            self.snapshoter.stop()

        logger.info("后处理平均FPS: %.1f", total_post_process_frame / post_process_loops if post_process_loops else 0)

    def _del_past_track(self, last_gc_time):
        time_for_del = time.time()
        if time_for_del - last_gc_time > self.gc_interval:
            expired_ids = []
            for tid, last_time in list(self.last_update_time_dict.items()):
                if time_for_del - last_time > self.max_history_age:
                    expired_ids.append(tid)

            for tid in expired_ids:
                if tid in self.world_xyt_history:
                    del self.world_xyt_history[tid]
                if tid in self.pixel_xy_history:
                    del self.pixel_xy_history[tid]
                if tid in self.occupy_history:
                    del self.occupy_history[tid]
                if tid in self.last_update_time_dict:
                    del self.last_update_time_dict[tid]
                if tid in self.last_valid_speed:
                    del self.last_valid_speed[tid]

            del_dur = time.time() - time_for_del
            logger.debug("gc: removed %d expired tracks, took %.2f ms", len(expired_ids), del_dur)

    @staticmethod
    def get_pad_box(box, img_shape, pad=100):
        img_w, img_h = img_shape[0], img_shape[1]
        x1 = int(box[0] - box[2] / 2) - pad if int(box[0] - box[2] / 2) - pad > 0 else int(box[0] - box[2] / 2)
        x2 = int(box[0] + box[2] / 2) + pad if int(box[0] + box[2] / 2) + pad < img_w else int(box[0] + box[2] / 2)
        y1 = int(box[1] - box[3] / 2) - pad if int(box[1] - box[3] / 2) - pad > 0 else int(box[1] - box[3] / 2)
        y2 = int(box[1] + box[3] / 2) + pad if int(box[1] + box[3] / 2) + pad < img_h else int(box[1] + box[3] / 2)
        return [x1, y1, x2, y2]

    def result_process(
        self,
        boxes,
        track_ids,
        cls_s,
        conf_s,
        orig_img,
        frame_idx,
        class_name,
        occupied_list,
        pil=False,
        frame=None,
    ):
        items_info_txt_list = []
        items_info = []
        vehicle_num = 0
        total_speed = 0
        vehicle_cls = [3, 4, 5, 6]


        for idx, (box, track_id, cls, conf) in enumerate(
            zip(boxes, track_ids, cls_s, conf_s)
        ):
            if cls in vehicle_cls:
                vehicle_num += 1

            if track_id not in self.items_set:
                self.class_count[class_name[cls]] += 1
                self.items_set.add(track_id)

            if occupied_list is not None:
                self.occupy_history[track_id] = occupied_list[idx]

            item_info_txt, item_info = self.get_standard_info(
                cls, track_id, pil, box, class_name, conf
            )
            item_info_txt, item_info = self.get_special_info(
                item_info_txt, item_info, track_id, class_name[cls], box, frame_idx, pil, orig_img
            )

            if 'velocity' in item_info:
                total_speed += abs(item_info['velocity'])

            items_info_txt_list.append(item_info_txt)
            items_info.append(item_info)

        if vehicle_num != 0:
            self.avg_speed = total_speed / vehicle_num
        else:
            self.avg_speed = 0

        return items_info, items_info_txt_list

    def result_disp(
        self,
        seg_results,
        detect_results,
        frame,
        info_txt_list,
        font_size,
        line_width,
        show_seg=False,
        show_detect=True,
        track_disp=True,
        pil=False,
    ):
        """
        在 frame 上原地绘制检测框与标牌,返回同一个 ndarray（不再产生整帧拷贝）。

        快路径（默认）：cv2 画框 + 行级文字 sprite 缓存,见 vp/io/fast_annotator.py。
        需要绘制分割 mask,或环境变量 VP_RENDER_BACKEND=pil 时,回退到原来的 PIL 实现。
        """
        need_masks = show_seg and seg_results is not None and seg_results.masks is not None
        if self.render_backend == "pil" or need_masks:
            return self._result_disp_pil(
                seg_results=seg_results,
                detect_results=detect_results,
                frame=frame,
                info_txt_list=info_txt_list,
                font_size=font_size,
                line_width=line_width,
                show_seg=show_seg,
                show_detect=show_detect,
                track_disp=track_disp,
                pil=pil,
            )

        if not show_detect or detect_results is None or detect_results.boxes is None:
            return frame

        boxes = detect_results.boxes
        if len(boxes) == 0:
            return frame

        # 一次同步取回全部字段：原先在循环里逐框 box.xyxy[0].cpu(),10 个框就是 10 次 GPU->CPU
        xyxy = boxes.xyxy.cpu().numpy()
        clss = boxes.cls.cpu().numpy().astype(int)

        # 按框面积降序占用绘制额度：近处/大目标优先,而不是 tensor 顺序里的前几个
        area = (xyxy[:, 2] - xyxy[:, 0]) * (xyxy[:, 3] - xyxy[:, 1])
        order = np.argsort(-area)[: self.max_draw_targets]

        # 字号与 PIL 路径保持一致：pil=True 时原实现用的是 font_size + 4
        annotator = self._get_fast_annotator(font_size + 4 if pil else font_size, line_width)
        for rank, idx in enumerate(order):
            cls = int(clss[idx])
            # 文字额度单独一档：框可以多画,标牌只给排在前面的几个
            txt = ""
            if (
                rank < self.max_label_targets
                and info_txt_list
                and cls not in self.NO_TEXT_CLASSES
            ):
                txt = info_txt_list[idx]
            annotator.draw(frame, xyxy[idx], txt, colors(cls))
        return frame

    def _get_fast_annotator(self, font_size, line_width):
        """FastAnnotator 与分辨率无关,构造一次即可复用（sprite 缓存也挂在它上面）。"""
        annotator = getattr(self, "fast_annotator", None)
        if annotator is None:
            annotator = FastAnnotator(font_size=font_size, lw=line_width)
            self.fast_annotator = annotator
        return annotator

    def _result_disp_pil(
        self,
        seg_results,
        detect_results,
        frame,
        info_txt_list,
        font_size,
        line_width,
        show_seg=False,
        show_detect=True,
        track_disp=True,
        pil=False,
    ):
        """原 PIL 绘制路径,保留作为回退（VP_RENDER_BACKEND=pil / 需要画 mask 时）。"""
        if self.first_process:
            self.annotator = M_Annotator(
                im=frame,
                line_width=line_width,
                font_size=font_size + 4 if pil else font_size,
                pil=pil,
                font="msyh.ttc",
            )
            self.first_process = False

        pil_start = time.time()
        self.annotator.update_img(frame, pil)
        pil_dur = (time.time() - pil_start) * 1e3
        logger.debug("annotator update: %.2f ms", pil_dur)

        color_mode = "class"
        masks_contour = False

        if seg_results is not None and seg_results.masks is not None and show_seg:
            pred_masks = seg_results.masks
            pred_boxes = seg_results.boxes

            img = LetterBox(pred_masks.shape[1:])(image=self.annotator.result())
            im_gpu = (
                torch.as_tensor(img, dtype=torch.float16, device=pred_masks.data.device)
                .permute(2, 0, 1)
                .flip(0)
                .contiguous()
                / 255
            )

            idx = (
                pred_boxes.id
                if pred_boxes.is_track and color_mode == "instance"
                else pred_boxes.cls
                if pred_boxes and color_mode == "class"
                else reversed(range(len(pred_masks)))
            )
            if masks_contour:
                self.annotator.contour_masks(
                    pred_masks.data, colors=[colors(x, True) for x in idx], im_gpu=im_gpu
                )
            else:
                self.annotator.masks(
                    pred_masks.data, colors=[colors(x, True) for x in idx], im_gpu=im_gpu
                )

        if detect_results is not None and detect_results.boxes is not None and show_detect:
            boxes = detect_results.boxes
            draw_num = 0
            for idx, box in enumerate(boxes):

                if draw_num >= self.max_draw_targets: #超出最大绘制目标数, 只统计不绘制
                    break

                draw_num += 1
                cls = int(box.cls[0].cpu().item())

                xyxy = box.xyxy[0].cpu().numpy()

                # cls 5/6(车辆) 只画框不画文字,见 NO_TEXT_CLASSES
                info_txt = "" if (not info_txt_list) or (cls in self.NO_TEXT_CLASSES) else info_txt_list[idx]
                self.annotator.draw_custom_box(xyxy, info_txt, color=colors(cls))

        return self.annotator.result()

    def get_standard_info(self, cls, track_id, pil, box, class_name, conf):
        info_enter = '\n'
        item_info_txt = ""

        if not pil:
            item_conf_txt = f"conf:{conf:.2f}"
        else:
            item_conf_txt = f"目标置信度:{conf:.2f}"
        item_info_txt += item_conf_txt + info_enter

        item_info = {}
        if not pil:
            item_class_txt = f"class:{class_name[cls]}" + info_enter
        else:
            item_class_txt = f"目标类别:{self.det_processor.CN_Classes[cls]}" + info_enter
        item_info_txt += item_class_txt

        if not pil:
            item_id_txt = f"Id:{track_id}" + info_enter
        else:
            item_id_txt = f"目标Id:{track_id}" + info_enter
        item_info_txt += item_id_txt

        if not pil:
            if track_id in self.occupy_history:
                if self.occupy_history[track_id] == 1:
                    item_location_txt = "Location State: Road  1" + info_enter
                elif self.occupy_history[track_id] == 0:
                    item_location_txt = "Location State: Road  0" + info_enter
                else:
                    item_location_txt = "Location State: Road -1" + info_enter
                item_info_txt += item_location_txt
                item_info['loc'] = str(self.occupy_history[track_id])
            else:
                item_location_txt = "Location State: None   " + info_enter
                item_info_txt += item_location_txt
                item_info['loc'] = None
        else:
            if track_id in self.occupy_history:
                if self.occupy_history[track_id] == 1:
                    item_location_txt = "目标位置: 道路  1" + info_enter
                elif self.occupy_history[track_id] == 0:
                    item_location_txt = "目标位置: 道路  0" + info_enter
                else:
                    item_location_txt = "目标位置: 道路 -1" + info_enter
                item_info['loc'] = str(self.occupy_history[track_id])
                item_info_txt += item_location_txt
            else:
                item_location_txt = "目标位置: 暂无   " + info_enter
                item_info_txt += item_location_txt
                item_info['loc'] = None

        item_info['loc'] = '1'
        item_info['class'] = str(cls + 1)
        item_info['id'] = str(track_id)

        x, y = box[0], box[1]
        w, h = box[2], box[3]
        pixel_xy = (x, y)

        # 原坐标映射逻辑已保留在下方注释中。新逻辑：zoom 作用到 fx/fy，角度不再做 90+ 转换。
        drone_info = self._get_drone_info()
        world_xy = self._pixel_to_world(pixel_xy, drone_info)

        # fig_locs = [int(x), int(1080 - y), 1]
        # height = (
        #     self.stream_service.active_streams[self.client_id]['drone_info']['relativeAltitude']
        #     + self.height_bias
        # )
        # zoom_times = self.zoom_factor
        # effective_height = height / zoom_times
        # d_theta = self.stream_service.active_streams[self.client_id]['drone_info']['pitchAngle']
        # g_theta = self.stream_service.active_streams[self.client_id]['drone_info']['gPitch']
        # theta = 90 + (d_theta + g_theta)
        # world_xy = self._f2w_matrix(fig_locs, effective_height, theta)

        if world_xy is not None:
            item_info['r_location_xy'] = [str(world_xy[0]), str(world_xy[1])]
        else:
            item_info['r_location_xy'] = [None, None]
        # 地理定位(经纬度)：遥测含 lat/lon/heading 时才计算（真实遥测或本地 mock）；
        # 字段缺失时 world_to_geo 返回 None，静默跳过，不影响现有链路。
        if world_xy is not None:
            try:
                from vp.locate.geodetic import world_to_geo  # 延迟导入,避免启动期依赖
                geo = world_to_geo(world_xy, drone_info, height_bias=self.height_bias)
                if geo is not None:
                    item_info['geo'] = geo
            except Exception as e:
                logger.debug("geo 转换跳过: %s", e)
        item_info['p_location_xy'] = [str(x), str(self.video_height - y)]
        item_info['p_size'] = str(w * h)
        item_info['p_w'] = str(w)
        item_info['p_h'] = str(h)
        # 检测器原始 xywh（左上角原点、y 不翻转）。算法服务的 frame 消息 box 直接用它，
        # 旧字段 p_location_xy 里的 y 是翻转过的，不能反推回原图坐标。
        item_info['p_box'] = [float(x), float(y), float(w), float(h)]
        item_info['class_name'] = class_name[cls]
        item_info['conf'] = str(conf)

        return item_info_txt, item_info

    def get_special_info(
        self, item_info_txt, item_info, track_id, cls_name, box, frame_idx, pil, orig_img
    ):
        
        info_enter = '\n'
        speed_classes = {'car', 'truck', 'garbage truck', 'watering truck'}
        pose_classes = set()  # {'cleaner', 'person'}
        ocr_classes = {'Road signs'}
        cp_classes = {'car', 'truck'}


        if cls_name in speed_classes:
            x, y = box[0], box[1]
            ground_x, ground_y = get_box_ground_point(box)

            world_xyt_list = self.world_xyt_history[track_id]
            pixel_xy_list = self.pixel_xy_history[track_id]

            self.last_update_time_dict[track_id] = time.time()

            # 原坐标映射逻辑已保留在下方注释中。新逻辑使用框底中心点，zoom 作用到 fx/fy，角度不再做 90+ 转换。
            drone_info = self._get_drone_info()
            world_xy = self._pixel_to_world((ground_x, ground_y), drone_info)
            world_xyt = world_xy + (frame_idx,) if world_xy is not None else None

            # fig_locs = np.array([int(x), int(1080 - y), 1])
            # height = (
            #     self.stream_service.active_streams[self.client_id]['drone_info']['relativeAltitude']
            #     + self.height_bias
            # )
            # zoom_times = self.zoom_factor
            # effective_height = height / zoom_times
            # d_theta = self.stream_service.active_streams[self.client_id]['drone_info']['pitchAngle']
            # g_theta = self.stream_service.active_streams[self.client_id]['drone_info']['gPitch']
            # theta = 90 + (d_theta + g_theta)
            # world_xy = self._f2w_matrix(fig_locs, effective_height, theta)
            # world_xyt = world_xy + [frame_idx]

            # 根据历史像素坐标判断速度方向，确定危险边缘
            danger_edge = None
            if len(pixel_xy_list) >= self.min_direction_frames:
                recent = pixel_xy_list[-self.min_direction_frames:]
                dx = recent[-1][0] - recent[0][0]
                dy = recent[-1][1] - recent[0][1]

                if abs(dy) >= abs(dx):
                    # 垂直方向为主
                    if dy > 0:
                        danger_edge = 'bottom'
                    else:
                        danger_edge = 'top'
                else:
                    # 水平方向为主
                    if dx > 0:
                        danger_edge = 'right'
                    else:
                        danger_edge = 'left'

            # 像素轨迹恢复为原来的检测框中心点，用于判断目标驶出方向；世界坐标仍使用框底中心点
            pixel_xy_list.append([x, y])
            if world_xyt is not None:
                world_xyt_list.append(world_xyt)

            if len(world_xyt_list) > self.frame_storage_num:
                world_xyt_list.pop(0)
            if len(pixel_xy_list) > self.frame_storage_num:
                pixel_xy_list.pop(0)

            # 计算边缘安全区
            margin_x = int(self.video_width * self.direction_edge_margin)
            margin_y = int(self.video_height * self.direction_edge_margin)

            # 检查所有历史位置是否都在安全范围内（远离危险边缘）
            all_in_safe = True
            if danger_edge:
                for px, py in pixel_xy_list:
                    if danger_edge == 'bottom' and py > self.video_height - margin_y:
                        all_in_safe = False
                        break
                    elif danger_edge == 'top' and py < margin_y:
                        all_in_safe = False
                        break
                    elif danger_edge == 'right' and px > self.video_width - margin_x:
                        all_in_safe = False
                        break
                    elif danger_edge == 'left' and px < margin_x:
                        all_in_safe = False
                        break

            voc_real_km_h = None
            if world_xyt is not None and len(world_xyt_list) >= 2 and all_in_safe:
                fly_speed = drone_info['horizontalSpeed']

                voc_real = calculate_velocity(
                    world_xyt_list,
                    drone_speed=fly_speed,
                    fps=self._get_mapping_fps(),
                    min_time_span=self.min_speed_time_span,
                )

                # 原速度计算调用：
                # voc_real = velocity_caculate(world_xyt_list, voc_bias=fly_speed)
                # voc_real_km_h = abs(voc_real * 3600 / 1e3)

                # voc_real 为 None 表示时间跨度不足 min_speed_time_span，本次不计算，沿用上次有效值
                if voc_real is not None:
                    km_h = abs(voc_real * 3600 / 1e3)

                    if km_h > self.max_reasonable_speed_km_h:
                        # 异常速度，丢弃本次计算，沿用上次有效值，不更新 last_valid_speed
                        logger.warning(
                            "track_id=%s 计算速度 %.1f km/h 超过上限 %.1f km/h，丢弃",
                            track_id, km_h, self.max_reasonable_speed_km_h,
                        )
                    else:
                        if km_h <= 5:
                            km_h = 0 if km_h < 2 else km_h / 5
                        voc_real_km_h = km_h
                        self.last_valid_speed[track_id] = voc_real_km_h

            # 本次未算出有效速度时，沿用上次有效值；没有则显示暂无
            if voc_real_km_h is None and track_id in self.last_valid_speed:
                voc_real_km_h = self.last_valid_speed[track_id]

            if voc_real_km_h is not None:
                item_info['velocity'] = voc_real_km_h
                if not pil:
                    item_speed_txt = f"speed: {voc_real_km_h:.1f} Km/h" + info_enter
                else:
                    item_speed_txt = f"目标速度: {voc_real_km_h:.1f} Km/h" + info_enter
                item_info_txt += item_speed_txt
            else:
                if not pil:
                    item_speed_txt = f"Speed:None " + info_enter
                else:
                    item_speed_txt = f"目标速度:暂无 " + info_enter
                item_info_txt += item_speed_txt

        if cls_name in pose_classes:
            if pil:
                pose_txt = '状态: 站立'
            else:
                pose_txt = 'Pose: Stand'
            item_info_txt += pose_txt + info_enter
            item_info['Pose'] = 'Stand'

            x1, y1, x2, y2 = self.get_pad_box(box, orig_img.shape, 100)
            y_c = (y1 + y2) / 2

            fixed_area_y_min = orig_img.shape[0] / 4 * 2
            fixed_area_y_max = orig_img.shape[0] / 4 * 3

            if y_c > fixed_area_y_min and y_c < fixed_area_y_max and track_id not in self.item_save:
                cut_area = orig_img[y1:y2, x1:x2, :]
                img_path = os.path.join(self.img_dir, f"{self.save_count}.jpg")
                self.save_count += 1
                cv2.imwrite(img_path, cut_area)
                self.item_save.add(track_id)

        if cls_name in ocr_classes and self.ocr_processor is not None:
            ocr_txt = self.ocr_processor(orig_img, box, track_id, frame_idx, cp_flag=False)
            item_info['plate'] = ocr_txt
            ocr_txt += info_enter
            if pil:
                ocr_txt = "字符:" + ocr_txt
            else:
                ocr_txt = "alphabet:" + ocr_txt
            item_info_txt += ocr_txt

        if (
            cls_name in cp_classes
            and self.ocr_processor is not None
            and self.task_name[:6] == "交通违停检测"
        ):
            ocr_txt = self.ocr_processor(orig_img, box, track_id, frame_idx, cp_flag=True)
            item_info['plate'] = ocr_txt
            ocr_txt += info_enter
            if pil:
                ocr_txt = "车牌:" + ocr_txt
            else:
                ocr_txt = "plate number:" + ocr_txt
            item_info_txt += ocr_txt

        return item_info_txt, item_info

    def _get_drone_info(self):
        if self.client_id not in self.stream_service.active_streams:
            return {
                'horizontalSpeed': 0,
                'pitchAngle': 0,
                'gPitch': 0,
                'relativeAltitude': 0,
            }
        return self.stream_service.active_streams[self.client_id]['drone_info']

    def _get_mapping_fps(self):
        return self.fps if self.fps and self.fps > 0 else 24.44

    def _pixel_to_world(self, pixel_xy, drone_info=None):
        if drone_info is None:
            drone_info = self._get_drone_info()
        # return pixel_to_world(
        #     pixel_xy,
        #     drone_info,
        #     self.zoom_factor,
        #     img_size=(self.video_width, self.video_height),
        #     height_bias=self.height_bias,
        # )
        return pixel_to_world(
            pixel_xy,
            drone_info,
            total_zoom=self.zoom_factor,
            img_size=(self.video_width, self.video_height),
            height_bias=self.height_bias,
        )
    

    def _f2w_matrix(self, fig_locs, Zw, theta):
        return f2w_matrix(fig_locs, Zw, theta)

    def _get_fake_items_info(self, fps):
        if self.fake_items_count == 0:
            eclapse_sec = random.randint(5, 10)
            self.fake_items_send_times = eclapse_sec * fps
            items_num = random.randint(3, 10)
            logger.info("更新上报目标, 数量: %d, 持续时间: %d s", items_num, eclapse_sec)

            for idx in range(items_num):
                item_info = {}
                item_info['class'] = "1"
                item_info['id'] = str(random.randint(1, 5000))
                item_info['p_location_xy'] = np.random.uniform(0, 1080, 2).tolist()
                item_info['r_location_xy'] = np.random.uniform(-40, 40, 2).tolist()
                item_info['velocity'] = 0
                self.items_info.append(item_info)

            self.fake_items_count += 1

        elif self.fake_items_count < self.fake_items_send_times:
            self.fake_items_count += 1
        elif self.fake_items_count == self.fake_items_send_times:
            self.fake_items_count = 0
            self.items_info = []

        return self.items_info

    def combine_results(self, detect_results, seg_results):
        if seg_results is not None:
            seg_frame = seg_results.plot(
                font_size=16, line_width=2, font="C:\\Windows\\Fonts\\msyh.ttc", boxes=False
            )
        else:
            seg_frame = detect_results.orig_img

        annotator = Annotator(
            seg_frame.copy(), line_width=1, font_size=12, font="C:\\Windows\\Fonts\\msyh.ttc"
        )

        if detect_results.boxes is not None:
            boxes = detect_results.boxes
            for box in boxes:
                xyxy = box.xyxy[0].cpu().numpy()
                conf = box.conf[0].cpu().item()
                cls = int(box.cls[0].cpu().item())
                label = f"{detect_results.names[cls]} {conf:.2f}"
                annotator.box_label(xyxy, label, color=colors(cls))

        return annotator.result()
