"""
vp.llm - 算法侧的 VLM 调用

- client    LLMClient：调 Ollama，供算法服务 /v1/analyze 使用

VLM 输出的解析（判定/置信度/严重等级）归后端：`backend/core/markdown.py`。
算法只负责把原始 markdown 返回给调用方，不再自己解析一份。

问答 Agent（原 qa.py）已迁至 backend/llm/qa.py；
事件分析器（原 analyzer.py）已删除，事件分析归后端。
"""

__all__ = []
