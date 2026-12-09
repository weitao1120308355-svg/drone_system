"""后端自带的通用工具：日志、Markdown、媒体运行时、录像上传。

2026-12-09 之后，`backend/` 对 `vp/` 的依赖为 **零**。这里四个模块原来是
`vp` 里的共享代码，现在各复制一份由后端自己维护：

    backend/core/
    ├── logging.py      日志配置（轮转、按模块分文件）
    ├── markdown.py     Markdown→HTML 渲染、VLM 输出解析
    ├── mediamtx.py     本地 MediaMTX 按需自启动
    └── trans_video.py  录像通过 SFTP 上传到远端

为什么是复制而不是抽公共包：
    两个服务要能各自独立打包、独立部署、单独换实现。抽公共包仍然耦合在同一
    代码树里，复制之后 `backend/` 整目录可以单独拷走运行。

复制的代价与处理：
    - `logging.py` / `mediamtx.py` / `trans_video.py`：算法侧只是"也用"，规则不常变。
    - `markdown.py`：解析规则可能随 VLM 输出模板调整。算法侧（`vp/llm/client.py`）
      解析自己刚生成的文本，后端解析磁盘上已存的 md，职责已分开；改规则时两边同步。

硬规矩（可直接用命令自检）：

    grep -rn "from vp\\|import vp" backend/ backend_main.py    # 必须为空
    grep -rn "from backend\\|import backend" vp/ algo_main.py # 必须为空
"""

__all__ = ['logging', 'markdown', 'mediamtx', 'trans_video']
