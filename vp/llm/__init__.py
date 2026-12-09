"""
vp.llm - 算法侧的 VLM 调用与输出解析

- client    LLMClient：调 Ollama，供算法服务 /v1/analyze 使用
- markdown  VLM 输出的 markdown 解析与渲染（算法 client 与后端共用）

问答 Agent（原 qa.py）已迁至 backend/llm/qa.py；
事件分析器（原 analyzer.py）已删除，事件分析归后端。
"""

from vp.llm.markdown import simple_markdown, extract_info

__all__ = ['simple_markdown', 'extract_info']
