"""全品类 Office 文件生成接口。"""
from __future__ import annotations

import io
import json
import os
import secrets
import tempfile
import zipfile
from datetime import datetime
from typing import Any, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_tenant
from app.db import get_db
from app.models import KnowledgeEntry, Meeting, Tenant
from app.services.office_agent import OfficeAgentError, generate_agent_office_spec
from app.services.officegen import MEDIA_TYPES, OfficeGenError, build_office_file

router = APIRouter(tags=["Office 生成"])
SCENARIO_PATTERN = "^(meeting|lecture|research|interview|discussion|other|auto)$"
STUDENT_SCENARIOS = {"lecture", "research", "interview"}


class OfficeGenerateRequest(BaseModel):
    format: str = Field("pptx", max_length=8)
    topic: str = Field("", max_length=200)
    natural_language: str = Field("", max_length=8000)
    outline: list[Any] = Field(default_factory=list)
    page_count: int = Field(6, ge=1, le=60)
    palette: str = Field("teal", max_length=40)
    template_name: str = Field("", max_length=120)
    font: str = Field("Arial", max_length=40)
    layouts: list[Any] = Field(default_factory=list)
    slides: list[dict[str, Any]] = Field(default_factory=list)
    sections: list[dict[str, Any]] = Field(default_factory=list)
    sheets: list[dict[str, Any]] = Field(default_factory=list)
    table: list[Any] = Field(default_factory=list)
    chart_type: str = Field("", max_length=30)
    chart_data: list[Any] = Field(default_factory=list)
    flow_steps: list[Any] = Field(default_factory=list)
    references: list[Any] = Field(default_factory=list)
    options: dict[str, Any] = Field(default_factory=dict)


class OfficeBatchRequest(BaseModel):
    files: list[OfficeGenerateRequest] = Field(default_factory=list)


class OfficeAgentRequest(OfficeGenerateRequest):
    scenario: str = Field("auto", pattern=SCENARIO_PATTERN)
    keyword: str = Field("", max_length=120)
    source_type: Optional[str] = Field(None, max_length=30)
    extra_notes: str = Field("", max_length=8000)


class OfficeAgentBatchRequest(OfficeAgentRequest):
    formats: list[str] = Field(default_factory=lambda: ["pptx", "docx", "xlsx"])


def _dump(model: OfficeGenerateRequest) -> dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump()
    return model.dict()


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


async def _find_office_sources(db: AsyncSession, tenant: Tenant, data: OfficeAgentRequest) -> list[dict[str, Any]]:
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
    entries = res.scalars().all()
    meeting_ids = [k.meeting_id for k in entries if k.meeting_id]
    meetings: dict[int, Meeting] = {}
    if meeting_ids:
        mres = await db.execute(select(Meeting).where(Meeting.tenant_id == tenant.id, Meeting.id.in_(meeting_ids)))
        meetings = {m.id: m for m in mres.scalars().all()}
    payload = []
    for k in entries:
        m = meetings.get(k.meeting_id) if k.meeting_id else None
        payload.append({
            "id": k.id,
            "meeting_id": k.meeting_id,
            "title": k.title,
            "source_type": k.source_type,
            "summary": k.summary,
            "key_points": _load(k.key_points_json, []),
            "tasks": _load(k.tasks_json, []),
            "tags": _load(k.tags_json, []),
            "raw_text": (m.content_text or "")[:2400] if m else "",
            "created_at": k.created_at.isoformat() if k.created_at else None,
        })
    return payload


def _safe_name(name: str, ext: str) -> str:
    cleaned = "".join(c for c in (name or "") if c not in '/\\:*?"<>|').strip()[:80]
    cleaned = cleaned or f"huiyi_office_{datetime.now().strftime('%Y%m%d')}"
    return f"{cleaned}.{ext}"


def _content_disposition(name: str, ext: str) -> str:
    filename = _safe_name(name, ext)
    ascii_name = f"huiyi_office_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}"
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(filename)}'


def _stream_file(data: bytes, media_type: str, title: str, ext: str, engine: str = "local_officegen") -> StreamingResponse:
    return StreamingResponse(
        io.BytesIO(data),
        media_type=media_type,
        headers={
            "Content-Disposition": _content_disposition(title, ext),
            "X-Huiyi-Office-Engine": engine,
            "X-Huiyi-Office-Format": ext,
        },
    )


def _tenant_export_dir(tenant: Tenant) -> str:
    root = os.path.join(tempfile.gettempdir(), "huiyi_office_exports", f"tenant_{tenant.id}")
    os.makedirs(root, exist_ok=True)
    return root


def _save_export(tenant: Tenant, title: str, ext: str, payload: bytes) -> dict[str, Any]:
    file_id = f"{secrets.token_urlsafe(12)}.{ext}"
    path = os.path.join(_tenant_export_dir(tenant), file_id)
    with open(path, "wb") as f:
        f.write(payload)
    return {
        "file_id": file_id,
        "filename": _safe_name(title, ext),
        "download_url": f"/v1/office/download/{file_id}",
        "content_type": MEDIA_TYPES.get(ext, "application/octet-stream"),
        "size_bytes": len(payload),
    }


@router.post("/office/generate", summary="生成单个 Office 文件")
async def generate_office_file(
    data: OfficeGenerateRequest,
    tenant: Tenant = Depends(get_current_tenant),
):
    del tenant
    spec = _dump(data)
    try:
        payload, media_type, ext = build_office_file(data.format, spec)
    except OfficeGenError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Office 文件生成失败：{e}")
    return _stream_file(payload, media_type, data.topic or "会意 Office 文件", ext)


@router.post("/office/generate/link", summary="生成 Office 文件并返回下载链接")
async def generate_office_file_link(
    data: OfficeGenerateRequest,
    tenant: Tenant = Depends(get_current_tenant),
):
    spec = _dump(data)
    try:
        payload, _, ext = build_office_file(data.format, spec)
    except OfficeGenError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Office 文件生成失败：{e}")
    return _save_export(tenant, data.topic or "会意 Office 文件", ext, payload)


async def _agent_office_spec(data: OfficeAgentRequest, db: AsyncSession, tenant: Tenant) -> tuple[dict[str, Any], str, list[dict[str, Any]]]:
    sources = await _find_office_sources(db, tenant, data)
    request_spec = _dump(data)
    notes = "\n\n".join(x for x in [data.natural_language.strip(), data.extra_notes.strip()] if x)
    if notes:
        request_spec["natural_language"] = notes
    spec, engine = await generate_agent_office_spec(data.format, request_spec, sources)
    return spec, engine, sources


@router.post("/office/agent/spec", summary="Agent 生成 Office 结构化预览")
async def generate_agent_office_spec_preview(
    data: OfficeAgentRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    try:
        spec, engine, sources = await _agent_office_spec(data, db, tenant)
    except OfficeAgentError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "engine": engine,
        "source_count": len(sources),
        "spec": spec,
    }


@router.post("/office/agent/generate", summary="Agent 调 Seed 生成结构并渲染 Office 文件")
async def generate_agent_office_file(
    data: OfficeAgentRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    try:
        spec, engine, sources = await _agent_office_spec(data, db, tenant)
        payload, media_type, ext = build_office_file(spec["format"], spec)
    except OfficeAgentError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OfficeGenError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Agent Office 文件生成失败：{e}")
    return _stream_file(payload, media_type, spec.get("topic") or data.topic or "会意 Office 文件", ext, engine=engine)


@router.post("/office/agent/link", summary="Agent 生成 Office 文件并返回下载链接")
async def generate_agent_office_file_link(
    data: OfficeAgentRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    try:
        spec, engine, sources = await _agent_office_spec(data, db, tenant)
        payload, _, ext = build_office_file(spec["format"], spec)
    except OfficeAgentError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except OfficeGenError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Agent Office 文件生成失败：{e}")
    out = _save_export(tenant, spec.get("topic") or data.topic or "会意 Office 文件", ext, payload)
    out.update({"engine": engine, "source_count": len(sources), "spec": spec})
    return out


@router.post("/office/agent/batch", summary="Agent 批量生成 Office ZIP")
async def batch_generate_agent_office_files(
    data: OfficeAgentBatchRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    formats = []
    for fmt in data.formats[:12]:
        fmt = str(fmt or "").strip().lower()
        if fmt in {"pptx", "docx", "xlsx"} and fmt not in formats:
            formats.append(fmt)
    if not formats:
        raise HTTPException(status_code=400, detail="formats 至少包含 pptx/docx/xlsx 中的一项")
    sources = await _find_office_sources(db, tenant, data)
    request_spec = _dump(data)
    notes = "\n\n".join(x for x in [data.natural_language.strip(), data.extra_notes.strip()] if x)
    if notes:
        request_spec["natural_language"] = notes

    buf = io.BytesIO()
    errors: list[str] = []
    engines: list[str] = []
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fmt in formats:
            item_spec = dict(request_spec)
            item_spec["format"] = fmt
            try:
                spec, engine = await generate_agent_office_spec(fmt, item_spec, sources)
                payload, _, ext = build_office_file(fmt, spec)
                engines.append(engine)
                zf.writestr(_safe_name(spec.get("topic") or data.topic or f"会意文件-{fmt}", ext), payload)
            except Exception as e:
                errors.append(f"{fmt}: {e}")
        if errors:
            zf.writestr("errors.txt", "\n".join(errors))
    if errors and len(errors) == len(formats):
        raise HTTPException(status_code=400, detail="批量生成全部失败：" + "; ".join(errors[:3]))

    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition": _content_disposition("会意AgentOffice批量导出", "zip"),
            "X-Huiyi-Office-Engine": ",".join(sorted(set(engines))) or "local_template",
            "X-Huiyi-Office-Source-Count": str(len(sources)),
            "X-Huiyi-Office-Errors": str(len(errors)),
        },
    )


@router.get("/office/download/{file_id}", summary="下载已生成的 Office 文件")
async def download_office_file(
    file_id: str,
    tenant: Tenant = Depends(get_current_tenant),
):
    if "/" in file_id or "\\" in file_id:
        raise HTTPException(status_code=400, detail="文件名不合法")
    path = os.path.join(_tenant_export_dir(tenant), file_id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="文件不存在或已过期")
    ext = file_id.rsplit(".", 1)[-1].lower() if "." in file_id else ""
    return FileResponse(path, media_type=MEDIA_TYPES.get(ext, "application/octet-stream"), filename=_safe_name("会意Office文件", ext or "bin"))


@router.post("/office/generate/upload", summary="基于上传模板生成 Office 文件")
async def generate_office_file_with_template(
    spec_json: str = Form(...),
    template: Optional[UploadFile] = File(None),
    tenant: Tenant = Depends(get_current_tenant),
):
    del tenant
    try:
        raw = json.loads(spec_json)
        data = OfficeGenerateRequest(**raw)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"spec_json 不是有效生成参数：{e}")
    template_bytes = None
    if template is not None:
        template_bytes = await template.read()
        if len(template_bytes) > 20 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="模板文件不能超过 20MB")
    spec = _dump(data)
    try:
        payload, media_type, ext = build_office_file(data.format, spec, template_bytes=template_bytes)
    except OfficeGenError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Office 文件生成失败：{e}")
    return _stream_file(payload, media_type, data.topic or "会意 Office 文件", ext, engine="local_officegen_template")


@router.post("/office/batch", summary="批量生成 Office 文件 ZIP")
async def batch_generate_office_files(
    data: OfficeBatchRequest,
    tenant: Tenant = Depends(get_current_tenant),
):
    del tenant
    if not data.files:
        raise HTTPException(status_code=400, detail="files 不能为空")
    if len(data.files) > 12:
        raise HTTPException(status_code=400, detail="单次最多批量导出 12 个文件")

    buf = io.BytesIO()
    errors: list[str] = []
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, item in enumerate(data.files, 1):
            spec = _dump(item)
            try:
                payload, _, ext = build_office_file(item.format, spec)
                zf.writestr(_safe_name(item.topic or f"会意文件{idx}", ext), payload)
            except Exception as e:
                errors.append(f"{idx}. {item.topic or item.format}: {e}")
        if errors:
            zf.writestr("errors.txt", "\n".join(errors))
    if errors and len(errors) == len(data.files):
        raise HTTPException(status_code=400, detail="批量生成全部失败：" + "; ".join(errors[:3]))

    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={
            "Content-Disposition": _content_disposition("会意Office批量导出", "zip"),
            "X-Huiyi-Office-Engine": "local_officegen_batch",
            "X-Huiyi-Office-Errors": str(len(errors)),
        },
    )
