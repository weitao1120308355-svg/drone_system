"""
数据库表定义

用 Python 类描述每张表，SQLAlchemy 负责翻译成数据库结构。
字段后的 `Mapped[...]` 说明类型；`Optional[X]` 表示该列可以为空。
（用 Optional 而非 `X | None`，以兼容 Python 3.9。）
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, DateTime, Double, Float, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.db.database import Base


class Event(Base):
    """事件 / 快照记录

    设计：共有字段做成真实列（方便筛选/排序）；
    类别专属属性统一放进 attributes(JSON 列)，各行的键不必固定。
    """
    __tablename__ = 'events'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True)
    trigger_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    category: Mapped[str] = mapped_column(String(64), index=True)

    # 检测阶段
    det_confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # VLM 分析阶段（各类别共有的结构化字段）
    is_real: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)                 # 判定 真实/误检
    analysis_confidence: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)   # 置信度 高/中/低
    severity: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)              # 严重等级 低/中/高
    suggestion: Mapped[Optional[str]] = mapped_column(Text, nullable=True)                  # 处置建议

    # 类别专属属性（JSON,键不必固定：plate/velocity/pose/load_state/sign_type/crack_risk...）
    attributes: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True, default=dict)


    # 地理定位（WGS84）：遥测含 lat/lon/heading 时由 vp/locate/geodetic.py 计算
    # 用 Double(64 位)：Float 是 32 位单精度，经纬度在 31°N 分辨率约 1m，与 h_acc 的 0.01m 精度矛盾
    lat: Mapped[Optional[float]] = mapped_column(Double, nullable=True)
    lon: Mapped[Optional[float]] = mapped_column(Double, nullable=True)
    alt_m: Mapped[Optional[float]] = mapped_column(Double, nullable=True)
    h_acc_m: Mapped[Optional[float]] = mapped_column(Double, nullable=True)   # 水平精度 (米)
    v_acc_m: Mapped[Optional[float]] = mapped_column(Double, nullable=True)   # 垂直精度 (米)
    # 其他
    image_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    analyze_result: Mapped[Optional[str]] = mapped_column(Text, nullable=True)              # 完整 markdown 原文


class InspectionRun(Base):
    """一次巡检的时间边界。同一连接可以启动多次。"""
    __tablename__ = 'inspection_runs'
    __table_args__ = (UniqueConstraint('session_id', 'started_at'),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(String(128))
    started_at: Mapped[datetime] = mapped_column(DateTime)
    task_name: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)


class VideoRun(Base):
    """视频 / 运行历史"""
    __tablename__ = 'video_runs'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    rtsp_url: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    duration: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    frame_count: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    vlm_time: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    video_path: Mapped[Optional[str]] = mapped_column(String(512), nullable=True)
    status: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)


class Config(Base):
    """系统配置（键值对，如 RTSP 地址、阈值等）"""
    __tablename__ = 'config'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    value: Mapped[Optional[str]] = mapped_column(Text, nullable=True)


class User(Base):
    """用户（登录功能后续再实现，表先建好）"""
    __tablename__ = 'users'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(32), default='user')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class QASession(Base):
    """一次连续问答会话，ended_at 为空时可以继续提问。"""
    __tablename__ = 'qa_sessions'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    ended_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)


class QAHistory(Base):
    """会话内的一轮问答及其查询依据。"""
    __tablename__ = 'qa_history'
    __table_args__ = (Index('ix_qa_history_session_turn', 'session_id', 'turn_number', unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[int] = mapped_column(ForeignKey('qa_sessions.id'))
    turn_number: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    question: Mapped[str] = mapped_column(Text)
    filters: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    mode: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    total: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    result_rows: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    answer: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    verified_query: Mapped[bool] = mapped_column(Boolean, default=False, server_default='0')
    source_turns: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
