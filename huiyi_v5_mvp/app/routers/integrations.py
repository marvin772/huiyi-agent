"""开放接口：供开会软件 / 自动化平台入站对接。

入站：传【录音 URL】或【文字】→ 会意返回结构化纪要 + 待办 + 公开只读分享链接。
通用设计，不绑定具体平台；任何能发 HTTP 请求的系统（钉钉/飞书机器人、腾讯会议、
Zapier、n8n、飞书多维表格等）都可调用。接口规范见自动生成的 /docs 与 /openapi.json。
"""
import json
import secrets
from typing import Optional, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, HttpUrl, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_tenant
from app.db import get_db
from app.models import Tenant, Meeting
from app.services.agent import _process_text, _process_audio

router = APIRouter(prefix="/integrations", tags=["开放接口 / 开会软件对接"])


class IngestRequest(BaseModel):
    title: str = Field("会议记录", max_length=200)
    text: Optional[str] = Field(None, description="会议/课堂文字（与 audio 二选一）")
    audio_url: Optional[HttpUrl] = Field(None, description="录音公网 URL（与 text 二选一）")
    audio_urls: Optional[List[HttpUrl]] = Field(None, description="已切片录音 URL 列表")
    language: str = Field("zh", pattern="^(zh|en)$")
    scenario: str = Field("meeting", pattern="^(meeting|lecture|discussion|other)$")
    tags: List[str] = Field(default_factory=list)
    extra_text: str = Field("", description="可选：配套课件/资料文字，并入一起整理")

    @model_validator(mode="after")
    def _validate(self):
        has_text = bool(self.text and self.text.strip())
        has_audio = bool(self.audio_url) or bool(self.audio_urls)
        if has_text == has_audio:
            raise ValueError("text 与 audio_url/audio_urls 必须且只能提供一种")
        return self


@router.post("/ingest", summary="入站：录音/文字 → 结构化纪要 + 公开分享链接")
async def ingest(
    data: IngestRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    if data.text and data.text.strip():
        raw = await _process_text(db, tenant, title=data.title, content=data.text,
                                  scenario=data.scenario, tags=data.tags)
    else:
        raw = await _process_audio(
            db, tenant, title=data.title,
            audio_url=str(data.audio_url) if data.audio_url else None,
            audio_urls=[str(u) for u in data.audio_urls] if data.audio_urls else None,
            language=data.language, scenario=data.scenario, tags=data.tags,
            extra_text=data.extra_text,
        )
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=500, detail="处理结果异常")
    if result.get("error"):
        raise HTTPException(status_code=502, detail=result["error"])

    share_path = share_url = None
    meeting_id = result.get("meeting_id")
    if meeting_id:
        m = (await db.execute(select(Meeting).where(
            Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))).scalar_one_or_none()
        if m:
            if not m.share_token:
                m.share_token = secrets.token_urlsafe(12)
                await db.commit()
                await db.refresh(m)
            share_path = f"/v1/share/{m.share_token}"
            share_url = str(request.base_url).rstrip("/") + share_path

    return {
        "success": True,
        "meeting_id": meeting_id,
        "title": result.get("title"),
        "conclusion": result.get("conclusion"),
        "key_decisions": result.get("key_decisions", []),
        "tasks": result.get("tasks", []),
        "tasks_created": result.get("tasks_created", 0),
        "share_path": share_path,
        "share_url": share_url,
    }
