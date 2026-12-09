"""vp 包的适配层：后端唯一允许出现 `vp.*` 的地方。

后端和算法服务共用一个仓库，但两者的职责完全不同：
算法只推理，后端只管业务。为了让这条边界在代码里也看得见，
后端对 `vp` 的所有调用都收口在这一层，上层模块只 import 这里的函数。

    backend/adapters/
    ├── logging.py    转发 vp.logging_config（唯一在模块级导入 vp 的例外）
    ├── database.py   转发 vp.db / vp.db.repo / vp.db.inspections（全部延迟导入）
    ├── llm.py        转发 vp.llm.markdown（纯文本处理，模块级导入）
    ├── qa.py         转发 vp.llm.qa（延迟导入，避免启动就拉 LangChain）
    └── media.py      转发 vp.runtime.mediamtx / vp.streaming.trans_video（延迟导入）

两条硬规矩：

1. `backend/` 下除本包以外，任何文件都不许出现 `from vp` 或 `import vp`。
   可以用 `grep -rn "from vp\\|import vp" backend/ | grep -v adapters/` 自检。
2. 涉及 `vp.db` 的函数必须函数内延迟导入：`vp/db/database.py` 在 import 时就按
   `VP_DB_PATH` 建 SQLAlchemy 引擎，模块级导入会让"先 import 后设环境变量"的
   调用方拿到错误的库文件。

将来把后端拆成独立部署单元时，只需要重写这一层（换成 HTTP 客户端或独立包），
上层 14 个业务模块一行都不用动。
"""

__all__ = ['database', 'llm', 'logging', 'media', 'qa']
