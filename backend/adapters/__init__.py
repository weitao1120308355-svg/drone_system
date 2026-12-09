"""vp 包的适配层：后端唯一允许出现 `vp.*` 的地方。

2026-12-09 边界重划之后，后端已经拥有自己的数据库与问答实现：

    backend/db/       原 vp/db，数据库归后端维护
    backend/llm/qa.py 原 vp/llm/qa.py，问答是后端功能

所以这一层只剩三样**两边共用**的东西，都不是业务代码：

    backend/adapters/
    ├── logging.py  转发 vp.logging_config（日志配置，算法侧也用）
    ├── llm.py      转发 vp.llm.markdown（VLM 输出解析规则，算法 client 也要用）
    └── media.py    转发 vp.runtime.mediamtx / vp.streaming.trans_video（媒体运行时）

为什么不把这三个也搬走：

- `logging_config`：算法服务和后端都要按模块分日志文件，复制会变成两份配置。
- `markdown`：算法服务的 `client.py` 要用 `parse_analyze_result` 构造 `/v1/analyze`
  的响应体，属于接口契约的一部分；后端解析同一份返回，所以两边共用。
- `mediamtx` / `trans_video`：算法侧的 `worker.py`、`service.py` 也在用。

两条硬规矩：

1. `backend/` 下除本包以外，任何文件都不许出现 `from vp` 或 `import vp`。
   自检：`grep -rn "from vp\\|import vp" backend/ | grep -v adapters/`
2. `vp/` 下不许出现 `from backend`（依赖方向不能反）。演示脚本已移到 `tools/`。
   自检：`grep -rn "from backend\\|import backend" vp/`
"""

__all__ = ['llm', 'logging', 'media']
