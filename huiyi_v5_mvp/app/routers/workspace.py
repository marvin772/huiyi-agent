"""聊天历史与总知识库接口"""
import io
import json
import zipfile
from datetime import datetime
from typing import Optional, List, Any, Dict
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc, func, or_
from app.db import get_db
from app.auth import get_current_tenant
from app.config import settings
from app.models import Tenant, ApiKey, ChatSession, ChatMessage, KnowledgeEntry, Meeting, MeetingSummary, Todo

router = APIRouter(tags=["聊天历史与知识库"])


def _norm_scene(value: Optional[str]) -> Optional[str]:
    if value in ("student", "overseas"):
        return "student"
    if value in ("organization", "general", "community", "personal"):
        return "organization"
    return None


class ChatSessionCreate(BaseModel):
    title: Optional[str] = Field(None, max_length=200)
    scene: Optional[str] = Field(None, max_length=20)


class ChatSessionOut(BaseModel):
    id: int
    title: str
    scene: Optional[str] = None
    message_count: int = 0
    created_at: datetime
    updated_at: datetime


class ChatMessageCreate(BaseModel):
    role: str
    content: str
    meta: Optional[Dict[str, Any]] = None


class ChatMessageOut(BaseModel):
    id: int
    session_id: int
    role: str
    content: str
    meta: Dict[str, Any] = {}
    created_at: datetime


class KnowledgeEntryOut(BaseModel):
    id: int
    meeting_id: Optional[int] = None
    title: str
    source_type: str
    summary: Optional[str] = None
    key_points: List[Any] = []
    tasks: List[Any] = []
    chart: Optional[Any] = None
    tags: List[str] = []
    created_at: datetime


class LocalBootstrapOut(BaseModel):
    api_key: str


async def _get_session(db: AsyncSession, tenant: Tenant, session_id: int) -> ChatSession:
    res = await db.execute(select(ChatSession).where(
        ChatSession.id == session_id, ChatSession.tenant_id == tenant.id))
    session = res.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="会话不存在")
    return session


def _message_out(m: ChatMessage) -> ChatMessageOut:
    meta = {}
    if m.meta_json:
        try:
            meta = json.loads(m.meta_json)
        except Exception:
            meta = {}
    return ChatMessageOut(
        id=m.id, session_id=m.session_id, role=m.role, content=m.content,
        meta=meta, created_at=m.created_at,
    )


def _knowledge_out(k: KnowledgeEntry) -> KnowledgeEntryOut:
    def load(raw, fallback):
        if not raw:
            return fallback
        try:
            return json.loads(raw)
        except Exception:
            return fallback

    return KnowledgeEntryOut(
        id=k.id,
        meeting_id=k.meeting_id,
        title=k.title,
        source_type=k.source_type,
        summary=k.summary,
        key_points=load(k.key_points_json, []),
        tasks=load(k.tasks_json, []),
        chart=load(k.chart_json, None),
        tags=load(k.tags_json, []),
        created_at=k.created_at,
    )


def _dt(value: Any) -> Optional[str]:
    return value.isoformat() if value else None


def _json_load(raw: Optional[str], fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _safe_name(name: str, fallback: str) -> str:
    cleaned = "".join(c for c in (name or "") if c not in '/\\:*?"<>|').strip()
    return (cleaned[:80] or fallback).replace("\n", " ")


def _markdown_backup(payload: Dict[str, Any]) -> str:
    lines = [
        "# 会意个人备份",
        "",
        f"- 导出时间：{payload['exported_at']}",
        f"- 对话：{len(payload['chat_sessions'])} 个",
        f"- 记录：{len(payload['meetings'])} 条",
        f"- 待办：{len(payload['tasks'])} 个",
        f"- 知识：{len(payload['knowledge'])} 条",
        "",
    ]
    if payload["meetings"]:
        lines += ["## 最近记录", ""]
        for m in payload["meetings"][:30]:
            lines.append(f"- {m['title']}（{m['created_at'] or ''}，{len(m['tasks'])} 个待办）")
        lines.append("")
    if payload["tasks"]:
        lines += ["## 待办", ""]
        for t in payload["tasks"][:80]:
            due = t["due_date"] or "无截止"
            lines.append(f"- [{t['status']}] {t['content']} · {t['assignee'] or '未分配'} · {due} · {t['priority']}")
        lines.append("")
    return "\n".join(lines)


@router.get("/local/bootstrap", response_model=LocalBootstrapOut, summary="本机前端引导")
async def local_bootstrap(db: AsyncSession = Depends(get_db)):
    if settings.APP_ENV.lower() == "production":
        raise HTTPException(status_code=404, detail="Not Found")
    res = await db.execute(
        select(ApiKey).where(ApiKey.is_active == True).order_by(ApiKey.id).limit(1)
    )
    api_key = res.scalar_one_or_none()
    if not api_key:
        raise HTTPException(status_code=404, detail="没有可用的本机 API Key")
    return LocalBootstrapOut(api_key=api_key.key)


@router.post("/chat/sessions", response_model=ChatSessionOut, summary="创建聊天会话")
async def create_chat_session(
    data: ChatSessionCreate,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    session = ChatSession(
        tenant_id=tenant.id,
        title=(data.title or "新对话").strip() or "新对话",
        scene=_norm_scene(data.scene),
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return ChatSessionOut(
        id=session.id, title=session.title, scene=session.scene, message_count=0,
        created_at=session.created_at, updated_at=session.updated_at,
    )


@router.get("/chat/sessions", response_model=List[ChatSessionOut], summary="列出聊天历史")
async def list_chat_sessions(
    limit: int = Query(30, ge=1, le=100),
    scene: Optional[str] = Query(None, description="按场景过滤：student/organization；不传=全部"),
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    stmt = select(ChatSession).where(ChatSession.tenant_id == tenant.id)
    scene_norm = _norm_scene(scene)
    if scene_norm:
        # 旧的无场景标签会话（scene IS NULL）在两端都显示，避免历史消失
        stmt = stmt.where(or_(ChatSession.scene == scene_norm, ChatSession.scene.is_(None)))
    stmt = stmt.order_by(desc(ChatSession.updated_at)).limit(limit)
    res = await db.execute(stmt)
    sessions = res.scalars().all()
    out = []
    for s in sessions:
        count_res = await db.execute(select(func.count()).select_from(ChatMessage)
                                     .where(ChatMessage.session_id == s.id))
        out.append(ChatSessionOut(
            id=s.id, title=s.title, scene=s.scene, message_count=count_res.scalar() or 0,
            created_at=s.created_at, updated_at=s.updated_at,
        ))
    return out


@router.get("/chat/sessions/{session_id}/messages", response_model=List[ChatMessageOut], summary="读取会话消息")
async def list_chat_messages(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    await _get_session(db, tenant, session_id)
    res = await db.execute(select(ChatMessage).where(
        ChatMessage.session_id == session_id, ChatMessage.tenant_id == tenant.id)
        .order_by(ChatMessage.id))
    return [_message_out(m) for m in res.scalars()]


@router.post("/chat/sessions/{session_id}/messages", response_model=ChatMessageOut, summary="追加会话消息")
async def append_chat_message(
    session_id: int,
    data: ChatMessageCreate,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    if data.role not in {"user", "assistant"}:
        raise HTTPException(status_code=400, detail="role 只能是 user 或 assistant")
    if not data.content.strip():
        raise HTTPException(status_code=400, detail="content 不能为空")

    session = await _get_session(db, tenant, session_id)
    msg = ChatMessage(
        tenant_id=tenant.id,
        session_id=session.id,
        role=data.role,
        content=data.content,
        meta_json=json.dumps(data.meta or {}, ensure_ascii=False),
    )
    db.add(msg)
    if data.role == "user" and session.title == "新对话":
        session.title = data.content.strip().replace("\n", " ")[:40]
    session.updated_at = datetime.utcnow()
    await db.commit()
    await db.refresh(msg)
    return _message_out(msg)


@router.delete("/chat/sessions/{session_id}", summary="删除聊天会话")
async def delete_chat_session(
    session_id: int,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    session = await _get_session(db, tenant, session_id)
    res = await db.execute(select(ChatMessage).where(ChatMessage.session_id == session.id))
    for msg in res.scalars():
        await db.delete(msg)
    await db.delete(session)
    await db.commit()
    return {"ok": True}


@router.get("/knowledge", response_model=List[KnowledgeEntryOut], summary="总知识库")
async def list_knowledge(
    keyword: Optional[str] = None,
    source_type: Optional[str] = None,
    scene: Optional[str] = None,
    tag: Optional[str] = None,
    from_date: Optional[datetime] = None,
    to_date: Optional[datetime] = None,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    q = select(KnowledgeEntry).where(KnowledgeEntry.tenant_id == tenant.id)
    scene_norm = _norm_scene(scene)
    if scene_norm:
        q = q.where(KnowledgeEntry.scene == scene_norm)
    if keyword:
        like = f"%{keyword}%"
        q = q.where(or_(
            KnowledgeEntry.title.ilike(like),
            KnowledgeEntry.summary.ilike(like),
            KnowledgeEntry.key_points_json.ilike(like),
            KnowledgeEntry.tasks_json.ilike(like),
            KnowledgeEntry.meeting_id.in_(
                select(Meeting.id).where(
                    Meeting.tenant_id == tenant.id,
                    or_(Meeting.title.ilike(like), Meeting.content_text.ilike(like)),
                )
            ),
        ))
    if source_type:
        q = q.where(KnowledgeEntry.source_type == source_type)
    if tag:
        q = q.where(KnowledgeEntry.tags_json.ilike(f"%{tag}%"))
    if from_date:
        q = q.where(KnowledgeEntry.created_at >= from_date)
    if to_date:
        q = q.where(KnowledgeEntry.created_at <= to_date)
    q = q.order_by(desc(KnowledgeEntry.created_at)).limit(limit)
    res = await db.execute(q)
    return [_knowledge_out(k) for k in res.scalars()]


@router.get("/local/backup", summary="导出个人数据备份")
async def export_local_backup(
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    sessions = (await db.execute(
        select(ChatSession).where(ChatSession.tenant_id == tenant.id).order_by(desc(ChatSession.updated_at))
    )).scalars().all()
    session_payload = []
    for s in sessions:
        msgs = (await db.execute(
            select(ChatMessage).where(ChatMessage.session_id == s.id, ChatMessage.tenant_id == tenant.id)
            .order_by(ChatMessage.id)
        )).scalars().all()
        session_payload.append({
            "id": s.id,
            "title": s.title,
            "created_at": _dt(s.created_at),
            "updated_at": _dt(s.updated_at),
            "messages": [{
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "meta": _json_load(m.meta_json, {}),
                "created_at": _dt(m.created_at),
            } for m in msgs],
        })

    meetings = (await db.execute(
        select(Meeting).where(Meeting.tenant_id == tenant.id).order_by(desc(Meeting.created_at))
    )).scalars().all()
    meeting_payload = []
    for m in meetings:
        summary = (await db.execute(
            select(MeetingSummary).where(MeetingSummary.meeting_id == m.id)
        )).scalar_one_or_none()
        todos = (await db.execute(
            select(Todo).where(Todo.meeting_id == m.id, Todo.tenant_id == tenant.id).order_by(Todo.id)
        )).scalars().all()
        meeting_payload.append({
            "id": m.id,
            "title": m.title,
            "status": m.status,
            "start_time": _dt(m.start_time),
            "participants": _json_load(m.participants, []),
            "content_text": m.content_text,
            "audio_url": m.audio_url,
            "error_message": m.error_message,
            "created_at": _dt(m.created_at),
            "updated_at": _dt(m.updated_at),
            "summary": {
                "conclusion": summary.conclusion,
                "key_decisions": _json_load(summary.key_decisions, []),
                "timeline": _json_load(summary.timeline, []),
                "next_steps": summary.next_steps,
                "structure_chart": _json_load(summary.structure_chart, None),
                "tokens_used": summary.tokens_used,
                "created_at": _dt(summary.created_at),
            } if summary else None,
            "tasks": [{
                "id": t.id,
                "content": t.content,
                "assignee": t.assignee,
                "due_date": _dt(t.due_date),
                "priority": t.priority,
                "status": t.status,
                "created_at": _dt(t.created_at),
                "updated_at": _dt(t.updated_at),
            } for t in todos],
        })

    all_tasks = (await db.execute(
        select(Todo).where(Todo.tenant_id == tenant.id).order_by(desc(Todo.created_at))
    )).scalars().all()
    task_payload = [{
        "id": t.id,
        "meeting_id": t.meeting_id,
        "content": t.content,
        "assignee": t.assignee,
        "due_date": _dt(t.due_date),
        "priority": t.priority,
        "status": t.status,
        "created_at": _dt(t.created_at),
        "updated_at": _dt(t.updated_at),
    } for t in all_tasks]

    knowledge_items = (await db.execute(
        select(KnowledgeEntry).where(KnowledgeEntry.tenant_id == tenant.id).order_by(desc(KnowledgeEntry.created_at))
    )).scalars().all()
    knowledge_payload = [_knowledge_out(k).model_dump(mode="json") for k in knowledge_items]

    exported_at = datetime.utcnow().isoformat() + "Z"
    payload = {
        "format": "huiyi-backup-v1",
        "exported_at": exported_at,
        "tenant": {
            "id": tenant.id,
            "name": tenant.name,
            "contact_email": tenant.contact_email,
            "created_at": _dt(tenant.created_at),
        },
        "chat_sessions": session_payload,
        "meetings": meeting_payload,
        "tasks": task_payload,
        "knowledge": knowledge_payload,
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("backup.json", json.dumps(payload, ensure_ascii=False, indent=2))
        zf.writestr("README.md", _markdown_backup(payload))
        for m in meeting_payload:
            safe = _safe_name(m["title"], f"meeting_{m['id']}")
            lines = [f"# {m['title']}", "", f"- 创建时间：{m['created_at'] or ''}", f"- 状态：{m['status']}", ""]
            if m["summary"] and m["summary"].get("conclusion"):
                lines += ["## 核心结论", "", m["summary"]["conclusion"], ""]
            if m["summary"] and m["summary"].get("key_decisions"):
                lines += ["## 关键内容", ""]
                lines += [f"- {x}" for x in m["summary"]["key_decisions"]]
                lines.append("")
            if m["tasks"]:
                lines += ["## 待办", ""]
                lines += [f"- [{t['status']}] {t['content']} · {t['assignee'] or '未分配'} · {t['due_date'] or '无截止'}" for t in m["tasks"]]
                lines.append("")
            if m["content_text"]:
                lines += ["## 原始内容", "", m["content_text"], ""]
            zf.writestr(f"meetings/{m['id']}_{safe}.md", "\n".join(lines))

    buf.seek(0)
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filename = f"huiyi_backup_{stamp}.zip"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/local/search", summary="全局搜索个人数据")
async def search_local_workspace(
    q: str = Query(..., min_length=1, max_length=100),
    limit: int = Query(8, ge=1, le=30),
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    keyword = q.strip()
    like = f"%{keyword}%"

    def snippet(text: Optional[str]) -> str:
        if not text:
            return ""
        compact = " ".join(str(text).split())
        pos = compact.lower().find(keyword.lower())
        if pos < 0:
            return compact[:160]
        start = max(0, pos - 50)
        return compact[start:start + 180]

    results: List[Dict[str, Any]] = []

    meetings = (await db.execute(
        select(Meeting).where(
            Meeting.tenant_id == tenant.id,
            or_(Meeting.title.ilike(like), Meeting.content_text.ilike(like)),
        ).order_by(desc(Meeting.created_at)).limit(limit)
    )).scalars().all()
    for m in meetings:
        results.append({
            "type": "meeting",
            "id": m.id,
            "title": m.title,
            "snippet": snippet(m.content_text),
            "created_at": _dt(m.created_at),
        })

    tasks = (await db.execute(
        select(Todo).where(
            Todo.tenant_id == tenant.id,
            or_(Todo.content.ilike(like), Todo.assignee.ilike(like)),
        ).order_by(desc(Todo.created_at)).limit(limit)
    )).scalars().all()
    for t in tasks:
        results.append({
            "type": "task",
            "id": t.id,
            "meeting_id": t.meeting_id,
            "title": t.content,
            "snippet": f"{t.assignee or '未分配'} · {t.status} · {t.priority}",
            "created_at": _dt(t.created_at),
        })

    knowledge = (await db.execute(
        select(KnowledgeEntry).where(
            KnowledgeEntry.tenant_id == tenant.id,
            or_(
                KnowledgeEntry.title.ilike(like),
                KnowledgeEntry.summary.ilike(like),
                KnowledgeEntry.key_points_json.ilike(like),
                KnowledgeEntry.tasks_json.ilike(like),
            ),
        ).order_by(desc(KnowledgeEntry.created_at)).limit(limit)
    )).scalars().all()
    for k in knowledge:
        results.append({
            "type": "knowledge",
            "id": k.id,
            "meeting_id": k.meeting_id,
            "title": k.title,
            "snippet": snippet(k.summary or k.key_points_json),
            "created_at": _dt(k.created_at),
        })

    messages = (await db.execute(
        select(ChatMessage, ChatSession).join(ChatSession, ChatSession.id == ChatMessage.session_id).where(
            ChatMessage.tenant_id == tenant.id,
            ChatMessage.content.ilike(like),
        ).order_by(desc(ChatMessage.created_at)).limit(limit)
    )).all()
    for msg, session in messages:
        results.append({
            "type": "chat",
            "id": msg.id,
            "session_id": session.id,
            "title": session.title,
            "snippet": snippet(msg.content),
            "created_at": _dt(msg.created_at),
        })

    order = {"meeting": 0, "task": 1, "knowledge": 2, "chat": 3}
    results.sort(key=lambda x: order.get(x["type"], 9))
    return {"query": keyword, "results": results[: limit * 4]}


# ============ 遗忘曲线复习 ============

class ReviewResult(BaseModel):
    remembered: bool


@router.get("/review/due", summary="今日待复习的知识点（遗忘曲线）")
async def review_due(
    scene: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    now = datetime.utcnow()
    conds = [KnowledgeEntry.tenant_id == tenant.id,
             or_(KnowledgeEntry.next_review_at == None,  # noqa: E711 旧条目视为待复习
                 KnowledgeEntry.next_review_at <= now)]
    scene_norm = _norm_scene(scene)
    if scene_norm:
        conds.append(KnowledgeEntry.scene == scene_norm)
    q = (select(KnowledgeEntry)
         .where(*conds)
         .order_by(KnowledgeEntry.next_review_at.asc().nullsfirst())
         .limit(50))
    out = []
    for k in (await db.execute(q)).scalars():
        out.append({
            "id": k.id, "title": k.title, "summary": k.summary,
            "stage": k.review_stage or 0, "next_review_at": _dt(k.next_review_at),
        })
    return {"due": out, "count": len(out)}


@router.post("/review/{entry_id}", summary="记录一次复习（记得/忘了）")
async def review_record(
    entry_id: int,
    data: ReviewResult,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    from app.services.review import advance
    res = await db.execute(select(KnowledgeEntry).where(
        KnowledgeEntry.id == entry_id, KnowledgeEntry.tenant_id == tenant.id))
    k = res.scalar_one_or_none()
    if not k:
        raise HTTPException(status_code=404, detail="知识点不存在")
    now = datetime.utcnow()
    new_stage, next_at = advance(k.review_stage or 0, data.remembered, now)
    k.review_stage = new_stage
    k.last_reviewed_at = now
    k.next_review_at = next_at
    await db.commit()
    return {"id": k.id, "stage": new_stage, "next_review_at": _dt(next_at)}


# ============ 写作辅助：知识库智能引用 ============

@router.get("/writing/suggest", summary="写作时按关键词匹配知识库 + 参考文献")
async def writing_suggest(
    q: str = Query(..., min_length=1, description="正在写的文字片段"),
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    from app.services.writing import match_entries, citations
    rows = (await db.execute(
        select(KnowledgeEntry).where(KnowledgeEntry.tenant_id == tenant.id))).scalars().all()
    entries = []
    for k in rows:
        kp = " ".join(_json_load(k.key_points_json, []) or []) if k.key_points_json else ""
        tags = " ".join(_json_load(k.tags_json, []) or []) if k.tags_json else ""
        entries.append({
            "id": k.id, "title": k.title, "summary": k.summary,
            "key_points": kp if isinstance(kp, str) else "", "tags": tags if isinstance(tags, str) else "",
            "year": k.created_at.year if k.created_at else "",
        })
    matched = match_entries(q, entries, limit=6)
    out = []
    for e in matched:
        snippet = (e.get("summary") or e.get("key_points") or "")[:120]
        out.append({"id": e["id"], "title": e["title"], "snippet": snippet,
                    "citations": citations(e["title"], e.get("year"))})
    return {"matches": out, "count": len(out)}
