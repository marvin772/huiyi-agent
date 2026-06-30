"""MVP 入口：直接处理文字/音频并沉淀到知识库"""
import json
import logging
from typing import Optional, List, Any, Dict

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel, Field, HttpUrl, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_tenant
from app.db import get_db
from app.models import Tenant
from app.services.agent import _process_text, _process_audio

router = APIRouter(prefix="/mvp", tags=["MVP 一键处理"])
logger = logging.getLogger(__name__)


@router.post("/material/extract", summary="抽取课件/资料文字（PDF/PPT/PPTX/Word/Excel/TXT/图片）")
async def extract_material(
    file: UploadFile = File(...),
    tenant: Tenant = Depends(get_current_tenant),
):
    from fastapi.concurrency import run_in_threadpool
    from app.services.materials import extract_text
    data = await file.read()
    if len(data) > 15 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="文件过大（上限 15MB）")
    try:
        text = await run_in_threadpool(extract_text, file.filename or "", data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"filename": file.filename, "chars": len(text), "text": text}


SCENARIO_PATTERN = "^(auto|meeting|lecture|research|interview|discussion|other)$"


class TextIntakeRequest(BaseModel):
    title: str = Field(..., max_length=200)
    content: str = Field(..., min_length=1)
    scenario: str = Field("meeting", pattern=SCENARIO_PATTERN)
    participants: List[str] = Field(default_factory=list)
    tags: List[str] = Field(default_factory=list)
    hint: str = Field("", max_length=500, description="分类优先信号：用户提示词/附件名，仅用于 auto 识别，不进摘要")


class AudioIntakeRequest(BaseModel):
    title: str = Field(..., max_length=200)
    meeting_id: Optional[int] = Field(None, description="上传阶段创建的待处理记录 ID；传入后处理会更新同一条记录")
    audio_url: Optional[HttpUrl] = None
    audio_urls: Optional[List[HttpUrl]] = None
    language: str = Field("zh", pattern="^(zh|en)$")
    scenario: str = Field("meeting", pattern=SCENARIO_PATTERN)
    tags: List[str] = Field(default_factory=list)
    extra_text: str = Field("", description="可选：配套课件/资料文字，会并入转写一起整理")
    hint: str = Field("", max_length=500, description="分类优先信号：用户提示词/附件名，仅用于 auto 识别，不进摘要")

    @model_validator(mode="after")
    def validate_audio_input(self):
        has_one = self.audio_url is not None
        has_many = bool(self.audio_urls)
        if has_one == has_many:
            raise ValueError("audio_url 和 audio_urls 必须且只能提供一个")
        return self


class MvpIntakeResponse(BaseModel):
    success: bool
    meeting_id: Optional[int] = None
    title: Optional[str] = None
    scenario: Optional[str] = None
    tags: List[str] = []
    conclusion: Optional[str] = None
    key_decisions: List[Any] = []
    tasks_created: int = 0
    tasks: List[Any] = []
    next_steps: Optional[str] = None
    has_structure_chart: bool = False
    view_url: Optional[str] = None
    error: Optional[str] = None


def _load_tool_result(raw: str) -> Dict[str, Any]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=500, detail="处理结果不是合法 JSON")
    if data.get("error"):
        raise HTTPException(status_code=502, detail=data["error"])
    return data


@router.post("/text", response_model=MvpIntakeResponse, summary="MVP：处理会议/课堂文字并入库")
async def process_text_mvp(
    data: TextIntakeRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    raw = await _process_text(
        db,
        tenant,
        title=data.title,
        content=data.content,
        participants=data.participants,
        scenario=data.scenario,
        tags=data.tags,
        hint=data.hint,
    )
    return MvpIntakeResponse(**_load_tool_result(raw))


@router.post("/audio", response_model=MvpIntakeResponse, summary="MVP：处理会议/课堂录音 URL 并入库")
async def process_audio_mvp(
    data: AudioIntakeRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    try:
        raw = await _process_audio(
            db,
            tenant,
            title=data.title,
            audio_url=str(data.audio_url) if data.audio_url else None,
            audio_urls=[str(u) for u in data.audio_urls] if data.audio_urls else None,
            language=data.language,
            scenario=data.scenario,
            tags=data.tags,
            extra_text=data.extra_text,
            hint=data.hint,
            meeting_id=data.meeting_id,
        )
    except Exception as e:
        logger.exception("mvp_audio_unhandled_error")
        raise HTTPException(status_code=502, detail=f"音频转写/整理异常：{e}")
    return MvpIntakeResponse(**_load_tool_result(raw))
