"""
测量"整帧 + 通用提示词"送入 VLM 的单次平均推理耗时 t_f，
用于估算"纯VLM每k帧抽1帧"方案的分均推理时长。

模型配置、图片编码方式、计时口径均与 LLM_Analyzer.infer 保持一致：
    - ChatOllama(model=qwen3.5:9b, temperature=0.1, num_ctx=16384, reasoning=False)
    - 图片以 JPEG -> base64 -> image_url 的形式传入
    - 单次总耗时 = 图片准备时间 + 模型推理时间

用法示例：
    # 1) 帧已存成图片
    python measure_vlm_frame_time.py --frames_dir frames --num 30 --fps 25 --k 25 50

    # 2) 直接从测试视频均匀抽帧
    python measure_vlm_frame_time.py --video test1.mp4 --num 30 --fps 25 --k 25 50

注意：测量时请停掉主流程（YOLO、其他VLM推理），保证GPU独占，否则耗时会偏高。
"""

import argparse
import base64
import csv
import glob
import os
import statistics
import tempfile
import time
from io import BytesIO

from PIL import Image

try:
    from langchain.messages import HumanMessage
except ModuleNotFoundError:
    from langchain_core.messages import HumanMessage
from langchain_ollama import ChatOllama


# 通用提示词：不依赖YOLO类别，要求结构化、简洁输出。
# 输出长度会明显影响耗时，建议让它与实际事件分析的输出长度相近（见脚本末尾的输出统计）。
DEFAULT_PROMPT = (
    "你是无人机道路巡检分析员。请分析这帧道路巡检画面。\n"
    "按以下结构简洁输出：\n"
    "### 1. 场景概述\n（一两句话）\n"
    "### 2. 主要目标与异常\n（列出画面中值得关注的目标及其状态）\n"
    "### 3. 风险与建议\n（风险等级：低/中/高，一句话建议）\n"
    "只依据画面作答，不要臆测。"
)


def collect_frames(args):
    """返回待测试的图片路径列表（均匀抽取 args.num 张）。"""
    if args.video:
        import cv2  # 仅在从视频抽帧时需要

        cap = cv2.VideoCapture(args.video)
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        if total <= 0:
            raise RuntimeError(f"无法读取视频帧数: {args.video}")
        out_dir = tempfile.mkdtemp(prefix="vlm_frames_")
        paths = []
        n = min(args.num, total)
        for i in range(n):
            idx = int(i * total / n)
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ok, frame = cap.read()
            if not ok:
                continue
            p = os.path.join(out_dir, f"frame_{idx:07d}.jpg")
            cv2.imwrite(p, frame)
            paths.append(p)
        cap.release()
        return paths

    exts = ("*.jpg", "*.jpeg", "*.png")
    files = []
    for e in exts:
        files.extend(glob.glob(os.path.join(args.frames_dir, e)))
    files = sorted(files)
    if not files:
        raise RuntimeError(f"目录下没有找到图片: {args.frames_dir}")
    n = min(args.num, len(files))
    step = len(files) / n
    return [files[int(i * step)] for i in range(n)]


def to_base64(path, max_side=None):
    img = Image.open(path).convert("RGB")
    if max_side:
        w, h = img.size
        scale = max_side / max(w, h)
        if scale < 1:
            img = img.resize((int(w * scale), int(h * scale)))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def run_one(llm, prompt, path, max_side):
    """对单帧推理一次，返回 (准备耗时, 推理耗时, 输出token数, 输入token数)。"""
    t0 = time.time()
    b64 = to_base64(path, max_side)
    content = [
        {"type": "text", "text": prompt},
        {"type": "image_url", "image_url": f"data:image/jpeg;base64,{b64}"},
    ]
    prepare = time.time() - t0

    t1 = time.time()
    result = llm.invoke([HumanMessage(content=content)])
    infer = time.time() - t1

    meta = getattr(result, "response_metadata", {}) or {}
    return prepare, infer, meta.get("eval_count"), meta.get("prompt_eval_count")


def pctl(values, q):
    values = sorted(values)
    if not values:
        return float("nan")
    idx = min(len(values) - 1, int(round(q * (len(values) - 1))))
    return values[idx]


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--frames_dir", help="已抽好的整帧图片目录")
    src.add_argument("--video", help="测试视频路径（均匀抽帧）")
    ap.add_argument("--num", type=int, default=30, help="测试帧数")
    ap.add_argument("--model", default=os.getenv("VP_OLLAMA_MODEL", "qwen3.5:9b"))
    ap.add_argument("--prompt_file", help="自定义通用提示词文件（txt）")
    ap.add_argument("--max_side", type=int, default=None,
                    help="图片长边缩放上限；默认不缩放，与现有流程一致")
    ap.add_argument("--fps", type=float, default=None, help="测试视频帧率，用于估算")
    ap.add_argument("--k", type=int, nargs="*", default=[], help="抽帧间隔（帧），可填多个")
    ap.add_argument("--csv", default="vp/llm/vlm_frame_time.csv", help="逐帧结果输出文件")
    args = ap.parse_args()

    prompt = DEFAULT_PROMPT
    if args.prompt_file:
        with open(args.prompt_file, "r", encoding="utf-8") as f:
            prompt = f.read()

    # 与 LLM_Analyzer 相同的模型配置
    llm = ChatOllama(
        model=args.model,
        temperature=0.1,
        num_ctx=16384,
        reasoning=False,
    )

    frames = collect_frames(args)
    print(f"共 {len(frames)} 帧，模型: {args.model}")

    # 预热：首次调用包含模型加载，不计入统计
    print("预热中（不计入统计）...")
    run_one(llm, prompt, frames[0], args.max_side)

    rows = []
    for i, p in enumerate(frames, 1):
        prep, infer, out_tok, in_tok = run_one(llm, prompt, p, args.max_side)
        total = prep + infer
        rows.append((os.path.basename(p), prep, infer, total, out_tok, in_tok))
        print(f"[{i:02d}/{len(frames)}] 总耗时 {total:.2f}s "
              f"(准备 {prep:.2f}s, 推理 {infer:.2f}s, 输出token {out_tok})")

    with open(args.csv, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["frame", "prepare_s", "infer_s", "total_s", "eval_tokens", "prompt_tokens"])
        w.writerows(rows)

    totals = [r[3] for r in rows]
    infers = [r[2] for r in rows]
    out_toks = [r[4] for r in rows if r[4] is not None]

    t_f = statistics.mean(totals)
    print("\n===== 单帧推理耗时统计（口径与 LLM_Analyzer 一致：准备 + 推理）=====")
    print(f"样本数          : {len(totals)}")
    print(f"平均总耗时 t_f  : {t_f:.2f} s")
    print(f"中位数          : {statistics.median(totals):.2f} s")
    print(f"标准差          : {statistics.pstdev(totals):.2f} s")
    print(f"P90             : {pctl(totals, 0.9):.2f} s")
    print(f"平均推理耗时    : {statistics.mean(infers):.2f} s")
    if out_toks:
        print(f"平均输出token数 : {statistics.mean(out_toks):.0f}")
        print("提示：若与实际事件分析的平均输出token数差距较大，"
              "可调整通用提示词的输出要求后重测，使两者可比。")

    if args.fps and args.k:
        print("\n===== 纯VLM（每k帧抽1帧）估算 =====")
        print(f"帧率 f = {args.fps} fps，t_f = {t_f:.2f} s")
        print(f"{'k':>6} {'分均调用次数':>14} {'分均推理时长(s)':>16}")
        for k in args.k:
            calls = 60.0 * args.fps / k
            print(f"{k:>6} {calls:>14.1f} {calls * t_f:>16.1f}")
        print("（估算值 = 分均调用次数 × t_f）")


if __name__ == "__main__":
    main()
