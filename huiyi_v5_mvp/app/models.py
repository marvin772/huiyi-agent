"""数据模型：租户、API Key、异步任务、会议、纪要、待办"""
from datetime import datetime
from typing import Optional, List
from sqlalchemy import String, Text, DateTime, ForeignKey, Integer, Boolean, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.db import Base


class Tenant(Base):
    """租户（一个客户 = 一个租户）"""
    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(100))
    contact_email: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # 配额
    monthly_audio_seconds_limit: Mapped[int] = mapped_column(Integer, default=36000)  # 月度音频秒数上限
    monthly_audio_seconds_used: Mapped[int] = mapped_column(Integer, default=0)
    deepseek_key: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # 每个用户自己的 DeepSeek key（未填走演示模式）
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())


class ApiKey(Base):
    """API Key，每个租户可以有多个"""
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    # 存储 hash 不存明文；但 MVP 阶段为了方便管理，存明文（前缀 hyk_ 已无歧义）
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100), default="default")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())


class User(Base):
    """登录账号（邮箱 + 密码）。一个用户对应一个租户，登录后用其 API Key 当令牌。"""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    email: Mapped[str] = mapped_column(String(200), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())


class AsyncTask(Base):
    """异步任务（ASR 转写、长任务总结等）"""
    __tablename__ = "async_tasks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)  # 业务 ID 如 asr_xxxx
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    task_type: Mapped[str] = mapped_column(String(20))  # asr / summary
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued / running / succeeded / failed
    input_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    result_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # 计费记账
    audio_seconds: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    tokens_used: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    # 可选 webhook 回调
    webhook_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())


class Meeting(Base):
    """会议（按 tenant 隔离）"""
    __tablename__ = "meetings"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    start_time: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    participants: Mapped[str] = mapped_column(Text, default="[]")  # JSON array of names
    content_text: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    audio_url: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending/processing/completed/failed
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    scene: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)  # student/organization：两端记录隔离
    share_token: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, unique=True, index=True)  # 公开只读分享
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())

    summary: Mapped[Optional["MeetingSummary"]] = relationship(back_populates="meeting", uselist=False, cascade="all, delete-orphan")
    tasks: Mapped[List["Todo"]] = relationship(back_populates="meeting", cascade="all, delete-orphan")


class MeetingSummary(Base):
    """会议纪要"""
    __tablename__ = "meeting_summaries"

    id: Mapped[int] = mapped_column(primary_key=True)
    meeting_id: Mapped[int] = mapped_column(ForeignKey("meetings.id"), unique=True)
    conclusion: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    key_decisions: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON list
    timeline: Mapped[Optional[str]] = mapped_column(Text, nullable=True)        # JSON list
    next_steps: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    structure_chart: Mapped[Optional[str]] = mapped_column(Text, nullable=True) # JSON tree
    tokens_used: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())

    meeting: Mapped["Meeting"] = relationship(back_populates="summary")


class Todo(Base):
    """待办事项（避免与 SQLAlchemy 异步任务表 AsyncTask 重名）"""
    __tablename__ = "todos"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    meeting_id: Mapped[Optional[int]] = mapped_column(ForeignKey("meetings.id"), nullable=True, index=True)
    content: Mapped[str] = mapped_column(Text)
    notes: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    assignee: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    due_date: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    priority: Mapped[str] = mapped_column(String(20), default="medium")  # high/medium/low
    status: Mapped[str] = mapped_column(String(20), default="todo")      # todo/in_progress/done
    postpone_count: Mapped[int] = mapped_column(Integer, default=0)       # 截止日被往后推的次数（情绪信号）
    depends_on: Mapped[Optional[str]] = mapped_column(Text, nullable=True)  # JSON：前置任务 id 列表（甘特依赖）
    is_milestone: Mapped[bool] = mapped_column(Boolean, default=False)      # 是否里程碑
    scheduled_start: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)  # 日历计划时段
    scheduled_end: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    recurrence: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)  # 重复：daily/weekly/monthly
    scene: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)  # student/organization：两端待办隔离
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())

    meeting: Mapped[Optional["Meeting"]] = relationship(back_populates="tasks")


class ChatSession(Base):
    """聊天历史会话"""
    __tablename__ = "chat_sessions"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="新对话")
    scene: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)  # student/organization；NULL=旧会话两端可见
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), onupdate=func.now())


class ChatMessage(Base):
    """聊天历史消息"""
    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("chat_sessions.id"), index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    meta_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now())


class KnowledgeEntry(Base):
    """总知识库条目：从每次处理后的会议/课堂纪要沉淀"""
    __tablename__ = "knowledge_entries"

    id: Mapped[int] = mapped_column(primary_key=True, index=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    meeting_id: Mapped[Optional[int]] = mapped_column(ForeignKey("meetings.id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(200))
    source_type: Mapped[str] = mapped_column(String(30), default="meeting")
    scene: Mapped[Optional[str]] = mapped_column(String(20), nullable=True, index=True)  # student/organization：两端知识库隔离
    summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    key_points_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tasks_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    chart_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tags_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # 遗忘曲线复习
    review_stage: Mapped[int] = mapped_column(Integer, default=0)
    next_review_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True, index=True)
    last_reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=func.now(), index=True)
