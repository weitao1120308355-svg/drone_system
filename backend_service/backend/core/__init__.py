"""后端自带的通用工具：日志、Markdown、媒体运行时、录像上传。

这四个模块原来是 `vp` 里的共享代码，现在都归后端自己维护，`backend/` 对 `vp/`
的依赖为 **零**。其中三个已经是全仓库的唯一实现，算法侧原本的副本都删掉了：

    backend/core/
    ├── logging.py      后端日志（logs/backend.log，按天轮转）
    ├── markdown.py     Markdown→HTML 渲染、VLM 输出解析（唯一实现）
    ├── mediamtx.py     本地 MediaMTX 按需自启动（唯一实现）
    └── trans_video.py  录像 SFTP 上传（唯一实现）

职责划分：

- **日志**：后端写 `logs/backend.log`，算法写 `logs/algo-*.log`，两份配置各管各的，
  互不影响，也不再共用同一份代码。
- **VLM 输出解析**：算法 `/v1/analyze` 只返回 `raw_markdown`；判定、置信度、严重等级
  由这里解析后入库（`backend/analysis/worker.py`）。
- **录像存储与上传**：算法只产出 mp4，存哪、传哪由后端决定。

硬规矩（可直接用命令自检）。必须扫整个服务目录，只查 backend/ 会漏掉 tools/、tests/：

    grep -rnE "^\\s*(from vp|import vp)" backend_service --include=*.py        # 必须为空
    grep -rnE "^\\s*(from backend|import backend)" algo_service --include=*.py  # 必须为空
"""

__all__ = ['logging', 'markdown', 'mediamtx', 'trans_video']
