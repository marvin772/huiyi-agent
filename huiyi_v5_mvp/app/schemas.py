"""请求/响应 Pydantic 模型"""
from datetime import datetime
from typing import Optional, List, Any, Dict
from pydantic import BaseModel, Field, HttpUrl, model_validator


# ============== ASR ==============

class AsrCreateRequest(BaseModel):
    audio_url: Optional[HttpUrl] = Field(None, description="音频文件的公网 URL（必须可被阿里云访问）", examples=["https://example.com/meeting.mp3"])
    audio_urls: Optional[List[HttpUrl]] = Field(None, description="已切片音频 URL 列表，会按顺序并发转写后拼接")
    language: str = Field("zh", description="音频主要语言：zh / en", examples=["zh"])
    webhook_url: Optional[HttpUrl] = Field(None, description="可选，转写完成时回调（POST）")

    @model_validator(mode="after")
    def validate_audio_input(self):
        has_one = self.audio_url is not None
        has_many = bool(self.audio_urls)
        if has_one == has_many:
            raise ValueError("audio_url 和 audio_urls 必须且只能提供一个")
        return self


class AsrSegment(BaseModel):
    start: float = Field(..., description="开始时间（秒）")
    end: float = Field(..., description="结束时间（秒）")
    text: str


class AsrResult(BaseModel):
    transcript: str = Field(..., description="完整转写文字")
    duration_seconds: Optional[float] = Field(None, description="音频时长（秒）")
    segments: List[AsrSegment] = Field(default_factory=list, description="按句切分（带时间戳）")


class TaskResponse(BaseModel):
    """统一的异步任务响应（提交时 + 查询时同一个 shape）"""
    task_id: str = Field(..., description="任务 ID", examples=["asr_a1b2c3d4"])
    task_type: str = Field(..., description="任务类型：asr / summary", examples=["asr"])
    status: str = Field(..., description="队列中 / 处理中 / 成功 / 失败", examples=["queued", "running", "succeeded", "failed"])
    poll_url: Optional[str] = Field(None, description="状态查询 URL")
    created_at: datetime
    updated_at: datetime
    result: Optional[Dict[str, Any]] = Field(None, description="status=succeeded 时才返回")
    error_message: Optional[str] = Field(None, description="status=failed 时才返回")


# ============== Summary ==============

class SummaryRequest(BaseModel):
    transcript: Optional[str] = Field(None, description="完整会议文字（与 asr_task_id 二选一）", examples=["...完整会议文字..."])
    asr_task_id: Optional[str] = Field(None, description="也可以直接传 ASR 任务 ID，本服务会自动取回 transcript")
    language: str = Field("zh", description="语言")
    custom_instructions: Optional[str] = Field(None, description="自定义补充指令（可选，例如「请重点关注产品决策」）")


class TaskItem(BaseModel):
    content: str
    assignee: Optional[str] = None
    due_date: Optional[str] = None
    priority: str = "medium"


class TimelineItem(BaseModel):
    time: Optional[str] = None
    event: str
    description: Optional[str] = None


class SummaryResult(BaseModel):
    conclusion: str = Field(..., description="会议核心结论摘要")
    key_decisions: List[str] = Field(default_factory=list, description="关键决策")
    tasks: List[TaskItem] = Field(default_factory=list, description="待办任务")
    timeline: List[TimelineItem] = Field(default_factory=list, description="时间线")
    next_steps: Optional[str] = Field(None, description="下一步行动")
    structure_chart: Optional[Dict[str, Any]] = Field(None, description="结构化思维导图（JSON 树）")
    tokens_used: Optional[int] = Field(None, description="本次调用消耗的 tokens（用于计费参考）")


# ============== Errors ==============

class ErrorResponse(BaseModel):
    error: str
    detail: Optional[str] = None
    request_id: Optional[str] = None
