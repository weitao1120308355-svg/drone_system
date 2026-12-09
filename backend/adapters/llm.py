"""LLM 文本处理适配：Markdown 渲染与 VLM 结果解析。

`vp.llm.markdown` 只做字符串处理，不加载模型、不连 Ollama，
所以这里可以模块级导入，和原来的行为一致。

真正的推理在算法服务的 `POST /v1/analyze`，后端只负责拼请求和解析返回。
"""

from vp.llm import simple_markdown
from vp.llm.markdown import (event_folder_order, extract_analysis_summary,
                             extract_info, parse_analyze_result)

__all__ = ['simple_markdown', 'event_folder_order', 'extract_analysis_summary',
           'extract_info', 'parse_analyze_result']
