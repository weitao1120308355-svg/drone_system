"""
LLMClient - /v1/analyze 用的纯推理客户端。

职责只有一件：把「若干张图片 + 一段完整提示词」交给本地模型，返回原始文本。

不做什么（都归后端）：
  - 不读 prompt_template/、不拼提示词——模板与上下文注入是后端的业务规则
    （`backend/analysis/prompt.py`）；
  - 不解析模型输出——判定/置信度/严重等级由 `backend/core/markdown.py` 处理；
  - 不启动后台线程、不扫客户端队列、不碰数据库和 snapshots 目录；
  - 没有 `while active_streams_num > 1: sleep(2)` 的让路循环（会让请求无限挂起）。

并发：用 Semaphore(1) 串行化，等待 + 推理合计超过 timeout 就抛 LLMTimeout。
"""

import base64
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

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
    def __init__(self, model=None, timeout_s=60):
        self.model = model or os.getenv("VP_OLLAMA_MODEL", "qwen3.5:9b")
        self.timeout_s = float(timeout_s)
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
    def analyze(self, images, prompt) -> dict:
        """用「图片 + 完整提示词」做一次同步推理，返回 VLM 原始文本。

        `prompt` 必须是调用方拼好的完整提示词（模板、上下文、图片数量说明都已在内）。
        算法不再读 prompt_template/，也不再自己注入变量。

        异常：LLMDisabled / LLMTimeout / ValueError（请求不合法）。
        """
        if not prompt:
            raise ValueError("prompt 不能为空")
        if not images:
            raise ValueError("images 不能为空")

        deadline = time.monotonic() + self.timeout_s

        if not self._sem.acquire(timeout=self.timeout_s):
            raise LLMTimeout("等待 LLM 空闲超时")

        try:
            remain = deadline - time.monotonic()
            if remain <= 0:
                raise LLMTimeout("等待 LLM 空闲超时")

            user_text = prompt
            data_urls = [self._to_data_url(img) for img in images]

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
            # 只返回 VLM 原始文本。
            # 判定/置信度/严重等级的解析与入库是后端的职责（backend/core/markdown.py），
            # 算法侧不再自己解析一份，避免两份正则各自漂移。
            return {'raw_markdown': raw or ""}
        finally:
            self._sem.release()
