"""
运行时线程配置 - 显式把 cv2 / torch 的并行度设回合理值

背景：paddle（OCR）初始化会把进程级 OMP 线程数改成 1,OpenCV 也会跟着退化到单线程,
而 cv2 内部线程数一旦被改过,后面再 setNumThreads 未必生效（取决于是否已经跑过并行区）。
所以这里不依赖"先备份再恢复",而是**显式指定目标值**,在流水线启动前和 OCR 初始化后各设一次。

环境变量：
  VP_CV2_THREADS     OpenCV 内部线程数,默认 min(16, cpu_count)
  VP_TORCH_THREADS   torch 算子线程数,默认 max(1, cpu_count // 2)
"""

import os

import cv2

from vp.logging_config import setup_logger

logger = setup_logger()


def _worker_procs() -> int:
    """当前配置的 worker 进程数（每个进程都会各开一份线程池,必须按进程数分摊）。"""
    raw = os.getenv('VP_WORKER_PROCS', '').strip()
    try:
        return max(1, int(raw)) if raw else 1
    except ValueError:
        return 1


def cv2_target_threads() -> int:
    raw = os.getenv('VP_CV2_THREADS', '').strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    cpu = os.cpu_count() or 4
    # 4 个 worker × 16 线程 = 64 线程会抢满 CPU,把 master 的 socket 心跳饿死（实测会掉连接）
    return max(2, min(16, cpu // _worker_procs()))


def torch_target_threads() -> int:
    raw = os.getenv('VP_TORCH_THREADS', '').strip()
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    cpu = os.cpu_count() or 4
    return max(2, cpu // (2 * _worker_procs()))


def apply_thread_tuning(tag: str = "") -> None:
    """把 cv2 / torch 的并行度显式设定（幂等,可在 OCR 初始化后再调一次）。"""
    n_cv = cv2_target_threads()
    try:
        cv2.setNumThreads(0)      # 先清零,避免之前被外部设成 1 之后设置不生效
        cv2.setNumThreads(n_cv)
    except Exception as e:
        logger.warning("设置 cv2 线程数失败: %s", e)

    n_torch = torch_target_threads()
    try:
        import torch
        torch.set_num_threads(n_torch)
    except Exception:
        n_torch = -1

    logger.info("线程配置%s: cv2=%d, torch=%d", f"({tag})" if tag else "",
                cv2.getNumThreads(), n_torch)
