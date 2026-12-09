"""后端服务：起流、收帧、判事件、存图入库、VLM 分析编排、问答。

算法（推理/推流）在独立的算法服务里，后端只通过 HTTP + WebSocket 调它。
入口是仓库根目录的 backend_main.py。

目录结构（按职责分层，依赖方向自下而上，无循环）：

    backend/
    ├── app.py            应用工厂：把下面这些组装成一个 Flask 应用
    ├── config.py         Settings：所有 BE_* 环境变量在这里落地
    ├── api/              对外接口层
    │   ├── routes.py       REST + Socket.IO（前端唯一入口）
    │   └── ws_shim.py      werkzeug 3.1 的 WebSocket 协议垫片
    ├── streaming/        单路流的生命周期
    │   ├── manager.py      起流/停流/终态/断连（7.1~7.4 全流程）
    │   ├── job.py          一路流的状态机 + 帧管道
    │   └── telemetry.py    遥测合并与转发
    ├── algo/             算法服务客户端
    │   └── client.py       HTTP 控制面 + 帧 WebSocket 数据面
    ├── capture/          画面采集（从 MediaMTX 拉流）
    │   ├── grabber.py      ffmpeg 裸帧 → 环形缓冲，供截图
    │   └── recorder.py     ffmpeg 转封装录像 + 结果目录清理
    ├── events/           事件域
    │   ├── judge.py        四道闸 + 去重的触发判定
    │   └── store.py        截图落盘、写 Event 表、推送 event_created
    ├── analysis/         流结束后的 VLM 分析
    │   └── worker.py       单线程队列，调 /v1/analyze 并回填数据库
    ├── db/               数据库（原 vp/db，2026-12-09 归后端）
    │   ├── database.py     engine / SessionLocal / init_db
    │   ├── models.py       Event / InspectionRun / QAHistory 等表
    │   ├── repo.py         事件查询与回填
    │   └── inspections.py  巡检任务区间
    ├── llm/              问答（原 vp/llm/qa.py）
    │   └── qa.py           会话历史落库，依赖 backend.db
    └── adapters/         对 vp 包的适配层（唯一允许 import vp.* 的地方）
        ├── logging.py      转发 vp.logging_config
        ├── llm.py          转发 vp.llm.markdown（VLM 输出解析）
        └── media.py        转发 mediamtx 与录像上传

依赖方向：api → streaming → {algo, capture, events, analysis} → db / llm → adapters → vp
反方向一律不允许；接口层不写业务逻辑，业务层不 import flask。

两条边界自检：
    grep -rn "from vp\|import vp" backend/ | grep -v adapters/     # 应为空
    grep -rn "from backend\|import backend" vp/                    # 应为空

注意：子包不做 eager re-export，避免 `python -c "import backend"` 时
把 flask / httpx / sqlalchemy 全部拉进来。需要什么就显式 import 什么。
"""

__all__ = []
