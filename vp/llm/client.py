"""
LLMClient - /v1/analyze 用的纯推理客户端。

与 LLM_Analyzer 的区别（必须）：
  - 不启动后台线程、不扫客户端队列、不碰数据库和 snapshots 目录；
  - 没有 `while active_streams_num > 1: sleep(2)` 的让路循环（在算法服务里会让请求无限挂起）；
  - 用 Semaphore(1) 串行化，等待 + 推理合计超过 timeout 就抛 LLMTimeout。

提示词拼接顺序沿用旧逻辑：触发信息 + 上下文 + 模板（analyzer.py:270-286）。
"""

import base64
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

from vp.llm.markdown import extract_analysis_summary, parse_analyze_result
from vp.logging_config import setup_logger

logger = setup_logger()

_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="llm-infer")


class LLMDisabled(Exception):
    """LLM 未启用（配置为 false 或初始化失败）。"""


class LLMTimeout(Exception):
    """等待 + 推理超过超时时间。"""


class LLMBusy(Exception):
    """排队超时（同一把信号量被占满）。"""


class LLMClient:
    def __init__(self, model=None, timeout_s=60, prompt_dir="prompt_template"):
        self.model = model or os.getenv("VP_OLLAMA_MODEL", "qwen3.5:9b")
        self.timeout_s = float(timeout_s)
        self.prompt_dir = prompt_dir
        self._sem = threading.Semaphore(1)
        self._llm = None
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ 内部
    def _get_llm(self):
        if self._llm is not None:
            return self._llm
        with self._lock:
            if self._llm is not None:
                return self._llm
            try:
                from langchain.messages import HumanMessage
            except ModuleNotFoundError:
                from langchain_core.messages import HumanMessage
            from langchain_ollama import ChatOllama

            self._HumanMessage = HumanMessage
            self._llm = ChatOllama(
                model=self.model,
                temperature=0.1,
                num_ctx=16384,
                reasoning=False,
            )
            return self._llm

    def _load_template(self, template):
        name = str(template).strip()
        if not name.endswith('.txt'):
            name = name + '.txt'
        path = os.path.join(self.prompt_dir, name)
        with open(path, 'r', encoding='utf-8') as f:
            return f.read()

    @staticmethod
    def _context_text(context):
        if not context:
            return ""
        trigger = []
        if context.get('track_id') is not None:
            trigger.append(f"触发本次事件的目标ID:{context.get('track_id')}")
        if context.get('category'):
            trigger.append(f"目标类别:{context.get('category')}")
        if context.get('frame_id') is not None:
            trigger.append(f"帧序号:{context.get('frame_id')}")
        rest = {k: v for k, v in context.items()
                if k not in ('track_id', 'category', 'frame_id')}
        parts = []
        if trigger:
            parts.append("\n".join(trigger) + "\n")
        if rest:
            parts.append(json.dumps(rest, ensure_ascii=False))
        return "\n".join(parts)

    @staticmethod
    def _to_data_url(raw: str) -> str:
        """data URL 原样返回；http(s) URL 下载后转成 base64 data URL。"""
        if raw.startswith('data:'):
            return raw
        if raw.startswith(('http://', 'https://')):
            import httpx
            resp = httpx.get(raw, timeout=10.0)
            resp.raise_for_status()
            b64 = base64.b64encode(resp.content).decode('ascii')
            mime = resp.headers.get('content-type', 'image/jpeg').split(';')[0]
            return f"data:{mime};base64,{b64}"
        raise ValueError("images 元素必须是 data URL 或 http(s) URL")

    # ------------------------------------------------------------------ 对外
    def analyze(self, images, context=None, template=None, prompt=None) -> dict:
        """同步推理，返回 6.7 的字段（不含 task_id）。

        异常：LLMDisabled / LLMTimeout / ValueError（请求不合法）。
        """
        deadline = time.monotonic() + self.timeout_s

        if not self._sem.acquire(timeout=self.timeout_s):
            raise LLMTimeout("等待 LLM 空闲超时")

        try:
            remain = deadline - time.monotonic()
            if remain <= 0:
                raise LLMTimeout("等待 LLM 空闲超时")

            template_text = self._load_template(template) if template else ""
            if not template_text and not prompt:
                raise ValueError("template 与 prompt 至少给一个")

            user_text = "\n".join(x for x in (
                self._context_text(context),
                prompt or "",
                template_text,
            ) if x)

            data_urls = [self._to_data_url(img) for img in images]
            if len(data_urls) < 4:
                user_text += f"\n本次实际提供 {len(data_urls)} 张截图，请只根据已提供的画面判断。\n"

            llm = self._get_llm()
            HumanMessage = getattr(self, '_HumanMessage')
            content = [{"type": "text", "text": user_text}]
            for url in data_urls:
                content.append({"type": "image_url", "image_url": url})
            messages = [HumanMessage(content=content)]

            future = _EXECUTOR.submit(llm.invoke, messages)
            try:
                result = future.result(timeout=max(0.1, deadline - time.monotonic()))
            except FutureTimeout:
                logger.warning("LLM 推理超时 (%.0fs)", self.timeout_s)
                raise LLMTimeout("推理超时")

            raw = result.content if hasattr(result, 'content') else str(result)
            raw = raw or ""
            fields = parse_analyze_result(raw)
            return {
                'is_real': fields['is_real'],
                'analysis_confidence': fields['analysis_confidence'],
                'severity': fields['severity'],
                'summary': extract_analysis_summary(raw),
                'raw_markdown': raw,
            }
        finally:
            self._sem.release()
