"""汇报生成：基于知识库生成真实 PPTX 文件。"""
import io
import json
from datetime import datetime
from typing import Optional, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, desc, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_tenant
from app.db import get_db
from app.models import Tenant, KnowledgeEntry, Meeting
from app.services.report_ppt import doubao_seed, build_pptx, sanitize_deck, fallback_deck, ReportPptError

router = APIRouter(tags=["汇报生成"])

SCENARIO_PATTERN = "^(meeting|lecture|research|interview|discussion|other|auto)$"
STUDENT_SCENARIOS = {"lecture", "research", "interview"}


class ReportPptRequest(BaseModel):
    topic: str = Field("", max_length=200)
    scenario: str = Field("research", pattern=SCENARIO_PATTERN)
    purpose: str = Field("group_meeting", max_length=80)
    audience: str = Field("", max_length=120)
    keyword: str = Field("", max_length=120)
    extra_notes: str = Field("", max_length=8000)
    slide_count: int = Field(8, ge=4, le=12)
    source_type: Optional[str] = Field(None, max_length=30)


def _load(raw: Optional[str], fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _scene_for_scenario(scenario: str) -> str:
    return "student" if scenario in STUDENT_SCENARIOS or scenario == "auto" else "organization"


def _source_for_scenario(scenario: str, explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    if scenario in STUDENT_SCENARIOS:
        return scenario
    if scenario in {"meeting", "discussion", "other"}:
        return scenario
    return None


def _knowledge_payload(k: KnowledgeEntry) -> dict[str, Any]:
    return {
        "id": k.id,
        "meeting_id": k.meeting_id,
        "title": k.title,
        "source_type": k.source_type,
        "summary": k.summary,
        "key_points": _load(k.key_points_json, []),
        "tasks": _load(k.tasks_json, []),
        "tags": _load(k.tags_json, []),
        "created_at": k.created_at.isoformat() if k.created_at else None,
    }


async def _find_sources(db: AsyncSession, tenant: Tenant, data: ReportPptRequest) -> list[dict[str, Any]]:
    q = select(KnowledgeEntry).where(KnowledgeEntry.tenant_id == tenant.id)
    q = q.where(KnowledgeEntry.scene == _scene_for_scenario(data.scenario))
    source_type = _source_for_scenario(data.scenario, data.source_type)
    if source_type:
        q = q.where(KnowledgeEntry.source_type == source_type)
    keyword = (data.keyword or data.topic or "").strip()
    if keyword:
        like = f"%{keyword}%"
        q = q.where(or_(
            KnowledgeEntry.title.ilike(like),
            KnowledgeEntry.summary.ilike(like),
            KnowledgeEntry.key_points_json.ilike(like),
            KnowledgeEntry.tags_json.ilike(like),
            KnowledgeEntry.meeting_id.in_(
                select(Meeting.id).where(
                    Meeting.tenant_id == tenant.id,
                    or_(Meeting.title.ilike(like), Meeting.content_text.ilike(like)),
                )
            ),
        ))
    q = q.order_by(desc(KnowledgeEntry.created_at)).limit(12)
    res = await db.execute(q)
    return [_knowledge_payload(k) for k in res.scalars().all()]


def _content_disposition(title: str) -> str:
    from urllib.parse import quote
    safe = "".join(c for c in title if c not in '/\\:*?"<>|').strip()[:80] or "huiyi_report"
    stamp = datetime.now().strftime("%Y%m%d")
    ascii_name = f"huiyi_report_{stamp}.pptx"
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(safe + ".pptx")}'


@router.post("/reports/pptx", summary="基于知识库生成汇报 PPTX")
async def generate_report_pptx(
    data: ReportPptRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    sources = await _find_sources(db, tenant, data)
    if not sources and not data.extra_notes.strip():
        raise HTTPException(status_code=400, detail="没有匹配到可生成 PPT 的知识库内容，请先归档资料或补充资料。")

    topic = (data.topic or "").strip() or {
        "research": "科研组会汇报",
        "lecture": "课堂汇报",
        "interview": "面试复盘汇报",
        "meeting": "会议汇报",
    }.get(data.scenario, "会意汇报")
    engine = "doubao_seed" if doubao_seed.is_available() else "local_template"
    try:
        raw_deck = await doubao_seed.generate_deck(
            topic=topic,
            purpose=data.purpose,
            audience=data.audience,
            scenario=data.scenario,
            source_items=sources,
            extra_notes=data.extra_notes,
            slide_count=data.slide_count,
        )
        deck = sanitize_deck(raw_deck, topic, sources, data.slide_count)
    except ReportPptError:
        engine = "local_template"
        deck = fallback_deck(topic, sources, data.slide_count)

    try:
        pptx = build_pptx(deck, sources)
    except ReportPptError as e:
        raise HTTPException(status_code=500, detail=str(e))
    return StreamingResponse(
        io.BytesIO(pptx),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={
            "Content-Disposition": _content_disposition(deck["title"]),
            "X-Huiyi-Source-Count": str(len(sources)),
            "X-Huiyi-Report-Engine": engine,
        },
    )
