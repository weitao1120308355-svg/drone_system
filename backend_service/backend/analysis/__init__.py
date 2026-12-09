"""流结束后的 VLM 分析。

- prompt  提示词拼接：读 `prompt_template/<class>.txt`、注入上下文、补截图数量说明。
          模板与注入是后端的业务规则，算法服务只收拼好的 prompt。
- worker  AnalysisWorker：单线程队列，按目录名倒序调算法服务 POST /v1/analyze，
          把返回的 markdown 写盘并回填 Event 表。

为什么是单线程：Ollama 只有一个模型常驻显存，并发请求只会互相排队，
还会把流式输出搅乱。串行反而更快、日志也好读。
"""

from backend.analysis.worker import AnalysisWorker

__all__ = ['AnalysisWorker']
