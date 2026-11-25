"""
检测处理器 - 封装 YOLO 检测模型和目标追踪器
"""

import os
import threading
import time
import cv2
import numpy as np
import torch
from ultralytics import YOLO

from vp.logging_config import setup_logger
logger = setup_logger()


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", "disable", "disabled"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        logger.warning("环境变量 %s=%r 不是整数, 使用默认值 %s", name, raw, default)
        return default


def _parse_int_set(raw: str) -> set:
    """把 "7,10" / "7 10" / "0-3" 解析成 {0,1,2,3,7,10}"""
    out = set()
    for part in str(raw or "").replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            try:
                out.update(range(int(a), int(b) + 1))
                continue
            except ValueError:
                pass
        try:
            out.add(int(part))
        except ValueError:
            logger.warning("无法解析的类别号: %r", part)
    return out


def filter_results_by_class_conf(results, class_conf_thresholds: dict, default_conf: float):
    """
    对 model.predict 返回的 results(支持 batch)按类别设置独立置信度阈值进行过滤。

    Args:
        results: model.predict(...) 返回的 Results 列表。
        class_conf_thresholds: {class_id: threshold},只需写出需要单独设置阈值的类别,
            例如想让类别2、7召回率更高, 就给它们更低的阈值：{2: 0.10, 7: 0.15}
        default_conf: 未在 class_conf_thresholds 中列出的类别使用的阈值,
            通常应等于原本 predict 时想用的全局阈值（如 0.25)。

    Returns:
        原地修改后的 results(每个 Results.boxes 被替换为过滤后的新 Boxes)。
    """
    if results is None:
        return results

    for r in results:
        boxes = r.boxes
        if boxes is None or len(boxes) == 0:
            continue

        cls = boxes.cls    # (N,) 每个框的类别
        conf = boxes.conf  # (N,) 每个框的置信度

        # 为每个框按其类别取出对应阈值
        thresholds = torch.full_like(conf, fill_value=float(default_conf))
        for cls_id, th in class_conf_thresholds.items():
            thresholds[cls == cls_id] = float(th)

        keep_mask = conf >= thresholds
        r.boxes = boxes[keep_mask]   # ultralytics Boxes 支持布尔索引,直接生成过滤后的新 Boxes

    return results


class Detect_Processor:
    def __init__(self):
        self.model_path = os.getenv(
            'VP_DETECT_MODEL',
            r"model_bin\best_batch8.engine",
        )
        self.model = YOLO(self.model_path, task='detect')
        self.tracker_process = Custom_Tracker()
        self.det_interval = 1
        self.cur_frame_idx = 0
        # 从 -1 开始,保证第一批就推理（原来首帧会因为 0-0>=1 不成立而整批空转）
        self.last_det_frame_idx = -1
        self.verbose = False
        self.show_det = True
        # 类别白名单：**不设置该环境变量时保持旧行为**（检测模型全部类别）,
        # 与改造前一致,避免现场没配变量就丢掉标线异常(cls10)。
        # 需要过滤时显式设置,例如 VP_DETECT_CLASSES="0-10"（含标线异常）或 "0-9"（排除）。
        _classes_env = os.getenv('VP_DETECT_CLASSES')
        if _classes_env is None or not _classes_env.strip():
            self.class_list = []
            self.class_filted = False
        else:
            self.class_list = sorted(_parse_int_set(_classes_env))
            self.class_filted = bool(self.class_list)
        self.conf = float(os.getenv('DETECT_CONF', 0.25))  #默认类别设置为0.25
        self.base_conf = float(os.getenv('DETECT_BASE_CONF', 0.15))

        # 目标类别置信度阈值设置,按类别单独设置阈值,未列出的类别使用默认阈值
        self.class_conf_thresholds = {
            9: 0.2,  # 渣土阈值降低
        }

        self.CN_Classes = {
            0: '垃圾',
            1: '行人',
            2: '环卫工人',
            3: '环卫垃圾车',
            4: '环卫洒水车',
            5: '汽车',
            6: '卡车',
            7: '道路裂缝',
            8: '交通标识',
            9: '渣土',
            10: '标线异常'
        }

        # FP16 推理：.pt 权重在 CUDA 上直接半精度跑,本机实测吞吐 +45%,检测框数量与 FP32 完全一致。
        # engine / onnx 自带精度,不能再传 half,否则权重类型冲突。
        exported = str(self.model_path).lower().endswith((".engine", ".onnx", ".openvino_model"))
        self.half = _env_flag('VP_DETECT_HALF', torch.cuda.is_available()) and not exported
        logger.info(
            "检测类别白名单: %s, FP16: %s, 统一走 ByteTrack(后端=%s, 相机运动补偿=%s, 丢失保留帧率=%d)",
            self.class_list if self.class_filted else "全部(未过滤)",
            self.half, getattr(self.tracker_process, 'track_backend', 'python'),
            self.tracker_process.motion_comp, self.tracker_process.frame_rate,
        )

    def __call__(self, img):
        result = None
        if self.cur_frame_idx - self.last_det_frame_idx >= self.det_interval:
            predict_kwargs = dict(verbose=False, conf=self.base_conf, half=self.half)
            if self.class_filted:
                result = self.model.predict(img, classes=self.class_list, **predict_kwargs)
            else:
                result = self.model.predict(img, **predict_kwargs)
            result = filter_results_by_class_conf(result, self.class_conf_thresholds, self.conf)
            self.tracker_process(result)

            self.last_det_frame_idx = self.cur_frame_idx

        self.cur_frame_idx += 1
        return result if result is not None else None


class CameraMotionCompensation:
    """相机运动补偿（CMC）：估计帧间全局平移,供 ByteTrack 在关联前把轨迹搬到当前帧坐标系。

    巡检时无人机一直在动,ByteTrack 的 Kalman 预测假设"目标自身匀速",
    相机平移会让预测框整体偏出真实位置,IoU 掉到阈值以下就断链、换新 ID。
    而下游 class_count 是按"新 ID"累加的,ID 一抖计数就虚高 —— 这是业务能看到的错误数字。
    BoT-SORT 的标准做法就是在关联前做这个补偿,这里用相位相关实现（160x90,约 0.17ms/帧）。

    局限：只处理平移,旋转/缩放（转向、变焦）没补。
    """

    def __init__(self, enabled: bool = True, size=(160, 90), min_resp: float = 0.15):
        self.enabled = bool(enabled)
        self.size = size
        self.min_resp = float(min_resp)
        self._prev = None
        self.last_shift = (0.0, 0.0)
        self.frames = 0

    def apply(self, img, dets=None):
        """返回 2x3 仿射矩阵（只含平移）,与 STrack.multi_gmc 的约定一致。"""
        H = np.eye(2, 3, dtype=np.float64)
        if not self.enabled or img is None:
            return H
        dx, dy = self.estimate_shift(img)
        if dx or dy:
            H[0, 2] = dx
            H[1, 2] = dy
        return H

    def estimate_shift(self, img):
        """返回 (dx, dy)；不可靠时返回 (0, 0)。每个有画面的帧只调用一次。"""
        w, h = self.size
        try:
            small = cv2.cvtColor(cv2.resize(img, (w, h), interpolation=cv2.INTER_LINEAR),
                                 cv2.COLOR_BGR2GRAY).astype(np.float32)
        except Exception:
            return (0.0, 0.0)
        prev, self._prev = self._prev, small
        self.frames += 1
        if prev is None or prev.shape != small.shape:
            return (0.0, 0.0)
        try:
            (dx, dy), resp = cv2.phaseCorrelate(prev, small)
        except Exception:
            return (0.0, 0.0)
        if not np.isfinite(dx) or not np.isfinite(dy) or resp < self.min_resp:
            # 纹理不足或画面突变（切换镜头、强光）,宁可不补偿
            return (0.0, 0.0)
        shift = (dx * img.shape[1] / w, dy * img.shape[0] / h)
        self.last_shift = shift
        return shift


class Custom_Tracker:
    """ByteTrack + 相机运动补偿（CMC）。

    所有类别统一走 ByteTrack,**不再按类别拆分**：
    巡检时无人机一直在动,不存在真正的静态目标；把某些类目摘出去单独匹配,
    会让同一个物理目标在不同路径下拿到不同 ID（甚至两套 ID 空间）,
    下游 class_count 按新 ID 累加,计数会直接虚高。

    为了让"统一走 ByteTrack"不退化性能,这里做两件事：
    1) 关联前用 GMC 补偿相机运动,避免无人机一动就断链换 ID；
    2) 丢失轨迹的保留时长可配（VP_TRACK_FRAME_RATE,默认按 30fps 算,
       原来写死 5 帧 ≈ 0.17s,漏检两次就换 ID）。
    """

    def __init__(self):
        from ultralytics.utils.checks import check_yaml
        from ultralytics.utils import YAML, IterableSimpleNamespace
        from vp.tracker.bytetracker import BYTETracker  #改进之后的ByteTracker

        tracker_cfg_path = check_yaml('bytetrack.yaml')
        cfg = IterableSimpleNamespace(**YAML.load(tracker_cfg_path))

        # frame_rate 决定丢失轨迹保留多久：max_time_lost = frame_rate/30*track_buffer。
        # 原来写死 5 => 只保留 5 帧,目标被遮挡/漏检几次就换 ID,是 ID 跳变的主要来源之一。
        self.frame_rate = max(1, _env_int('VP_TRACK_FRAME_RATE', 30))
        self.tracker = BYTETracker(args=cfg, frame_rate=self.frame_rate)

        self.total_process_frame = 0
        self.track_enable = True

        # 相机运动补偿：默认开。VP_MATCH_MOTION_COMP=false 可关掉（无人机悬停场景省 0.17ms/帧）
        self.motion_comp = _env_flag('VP_MATCH_MOTION_COMP', True)
        self.gmc = CameraMotionCompensation(enabled=self.motion_comp)
        if self.motion_comp:
            # BYTETracker.update 里已有 GMC 钩子：hasattr(self,'gmc') 时会在关联前
            # 用 warp 对已有轨迹做 multi_gmc（平移 + 协方差变换）
            self.tracker.gmc = self.gmc

        # 极端兜底：单帧框数超过该值时只跟踪置信度最高的一部分。
        # 默认 0 = 不限制 —— 丢框等于该目标本帧没有 ID（下游会当成新目标）,
        # 宁可慢也不要丢 ID,所以不默认开启。
        self.max_track_dets = max(0, _env_int('VP_TRACK_MAX_DETS', 0))

        # 跟踪后端：VP_TRACK_BACKEND = auto(默认) / cpp / python。
        # auto = 编译过 C++ 扩展(third_party/bytetrack_cpp)就用 C++,没编译回退 Python。
        # 两者用同一份 bytetrack.yaml 参数、同样的 CMC,行为对齐；C++ 版关联阶段
        # 释放 GIL,多路流的 tracker 才能真正并行,这是它的核心收益。
        self.cpp_tracker = None
        backend = (os.getenv('VP_TRACK_BACKEND') or 'auto').strip().lower()
        if backend not in ('cpp', 'python', 'auto'):
            logger.warning("VP_TRACK_BACKEND=%r 无效(应为 auto/cpp/python), 使用 auto", backend)
            backend = 'auto'
        if backend != 'python':
            try:
                from vp.tracker import cpp_backend as _cpp
                mod = _cpp.load()
            except Exception as e:  # pragma: no cover - 取决于本机是否编译过
                mod = None
                logger.warning("加载 C++ ByteTrack 扩展失败: %s: %s", type(e).__name__, e)
            if mod is not None:
                # 参数与 Python 版(BYTETracker)对齐：
                # track_thresh <- track_high_thresh(第一阶段高分阈值)
                # high_thresh  <- new_track_thresh(未匹配轨迹保活/新轨迹阈值)
                # max_age      <- track_buffer 按帧率折算(与 max_time_lost 同式)
                max_age = max(1, round(self.frame_rate / 30 * float(getattr(cfg, 'track_buffer', 30))))
                self.cpp_tracker = mod.ByteTracker(
                    track_thresh=float(getattr(cfg, 'track_high_thresh', 0.25)),
                    high_thresh=float(getattr(cfg, 'new_track_thresh', 0.25)),
                    match_thresh=float(getattr(cfg, 'match_thresh', 0.8)),
                    max_age=max_age,
                )
                self.backend = 'cpp'
                logger.info(
                    "跟踪后端: C++ ByteTrack (max_age=%d, 参数来自 bytetrack.yaml)", max_age)
        if self.cpp_tracker is None:
            self.backend = 'python'
            if backend == 'cpp':
                logger.warning("VP_TRACK_BACKEND=cpp 但扩展不可用, 已回退 Python 实现")
            else:
                logger.info("跟踪后端: Python ByteTrack")
        self.track_backend = self.backend

    def __call__(self, detect_result):
        start_time = time.time()

        if self.track_enable:
            for i, result in enumerate(detect_result):
                if result is None:
                    continue
                boxes = getattr(result, "boxes", None)
                if boxes is None or len(boxes) == 0:
                    # 本帧无目标：结果保持原样,但必须推进补偿器的帧序,
                    # 否则相位相关会拿隔了好几帧的画面去比,估出错的位移
                    if self.motion_comp:
                        self.gmc.apply(getattr(result, "orig_img", None), None)
                    continue

                merged = self._merge_tracks(result, boxes)
                if merged is None:
                    continue
                detect_result[i].update(**{"boxes": torch.as_tensor(merged)})
                self.total_process_frame += 1

        end_time = time.time()
        logger.debug("tracker duration: %.2f ms", (end_time - start_time) * 1e3)

    def _merge_tracks(self, result, boxes):
        """返回 7 列 [x1,y1,x2,y2,track_id,score,cls]；无可用轨迹时返回 None。"""
        cpu_boxes = boxes.cpu() if isinstance(boxes.data, torch.Tensor) else boxes
        data = np.asarray(cpu_boxes.data)
        if data.ndim != 2 or data.shape[1] < 6:
            return None

        if self.max_track_dets and len(data) > self.max_track_dets:
            order = np.argsort(-data[:, 4])[: self.max_track_dets]
            logger.warning(
                "单帧目标 %d 个超过 VP_TRACK_MAX_DETS=%d,只跟踪置信度最高的部分"
                "（被丢掉的框本帧没有 ID,不建议开启）",
                len(data), self.max_track_dets,
            )
            cpu_boxes = cpu_boxes[torch.as_tensor(order)]
            data = np.asarray(cpu_boxes.data)

        # C++ 后端：CMC 需要在 update 前显式 shift（Python 版是在 BYTETracker.update
        # 内部的 gmc 钩子做的）。每帧有画面的路径只会走这里或空框分支之一,
        # 所以 _prev 帧序只会被推进一次。
        if self.cpp_tracker is not None:
            if self.motion_comp:
                img = getattr(result, "orig_img", None)
                if img is not None:
                    dx, dy = self.gmc.estimate_shift(img)
                    if dx or dy:
                        self.cpp_tracker.shift(dx, dy)
            # data 列序 [x1,y1,x2,y2,conf,cls],与扩展入参约定一致
            tracks = self.cpp_tracker.update(np.ascontiguousarray(data[:, :6], dtype=np.float32))
            if tracks is None or not len(tracks):
                return None
            # C++ 直接返回 7 列 [x1,y1,x2,y2,track_id,score,cls],无需再去掉 idx 列
            return np.asarray(tracks, dtype=np.float32)

        tracks = self.tracker.update(
            cpu_boxes,
            getattr(result, "orig_img", None),
            getattr(result, "feats", None),
        )
        if tracks is None or not len(tracks):
            return None
        # tracks 为 8 列 [x1,y1,x2,y2,track_id,score,cls,idx],去掉末列 idx
        return np.asarray(tracks[:, :-1], dtype=np.float32)

    def stop(self):
        self.running = False


class CppTracker:
    def __init__(self):
        import byte_tracker

        self.tracker = byte_tracker.BYTETracker(frame_rate=30, track_buffer=30)
        self.total_process_frame = 0
        self.track_enable = True

    def __call__(self, detect_result):
        start_time = time.time()

        if self.track_enable:
            for i, result in enumerate(detect_result):
                det = result.boxes.cpu().numpy()
                det_box_xyxy = det.xyxy
                conf = det.conf[np.newaxis, :]
                cls = det.cls[np.newaxis, :]
                cls_conf = np.concatenate((cls, conf), axis=0).T
                track_input = np.concatenate((cls_conf, det_box_xyxy), axis=1)
                tracks = self.tracker.update(track_input)

                if len(tracks) == 0:
                    continue
                tracks = np.array(tracks)
                idx = tracks[:, -1].astype(int)
                detect_result[i] = result[idx]
                update_args = {"boxes": torch.as_tensor(tracks[:, :-1])}
                detect_result[i].update(**update_args)
                self.total_process_frame += 1

        end_time = time.time()
        logger.debug("tracker duration: %.2f ms", (end_time - start_time) * 1e3)

    def stop(self):
        self.running = False
