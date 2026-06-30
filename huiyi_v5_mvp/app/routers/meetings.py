"""会议 / 任务 最小 CRUD 接口（给 Agent + 直接查询用）"""
import json
import io
import secrets
from typing import List, Optional, Any
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse, PlainTextResponse, HTMLResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc, func, or_, delete, update
from app.db import get_db
from app.auth import get_current_tenant
from app.models import Tenant, Meeting, MeetingSummary, Todo, KnowledgeEntry
from app.services.emotion import analyze_task_emotion
from app.services.student_items import infer_student_kind, normalize_student_kind, pack_notes_with_kind, split_notes_meta

router = APIRouter(tags=["会议与待办"])


# ============ Schemas ============

class MeetingBrief(BaseModel):
    id: int
    title: str
    status: str
    has_summary: bool
    task_count: int
    source_type: Optional[str] = None
    created_at: datetime

class MeetingDetail(BaseModel):
    id: int
    title: str
    status: str
    content_text: Optional[str] = None
    participants: List[str] = []
    conclusion: Optional[str] = None
    key_decisions: List[str] = []
    timeline: List[Any] = []
    next_steps: Optional[str] = None
    structure_chart: Optional[Any] = None
    tasks: List["TodoItem"] = []
    source_type: Optional[str] = None
    created_at: datetime

class TodoItem(BaseModel):
    id: int
    content: str
    notes: Optional[str] = None
    assignee: Optional[str] = None
    due_date: Optional[datetime] = None
    priority: str
    status: str
    meeting_id: Optional[int] = None
    meeting_title: Optional[str] = None
    emotion_label: Optional[str] = None
    emotion_advice: Optional[str] = None
    depends_on: List[int] = []
    is_milestone: bool = False
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    recurrence: Optional[str] = None
    scene: Optional[str] = None
    student_kind: Optional[str] = None

def _norm_scene(value: Optional[str]) -> Optional[str]:
    if value in ("student", "overseas"):
        return "student"
    if value in ("organization", "general", "community", "personal"):
        return "organization"
    return None


class TodoCreate(BaseModel):
    content: str
    notes: Optional[str] = None
    assignee: Optional[str] = None
    priority: str = "medium"
    due_date: Optional[datetime] = None
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    recurrence: Optional[str] = None
    meeting_id: Optional[int] = None
    scene: Optional[str] = None
    student_kind: Optional[str] = None

class TodoUpdate(BaseModel):
    content: Optional[str] = None
    notes: Optional[str] = None
    status: Optional[str] = None
    assignee: Optional[str] = None
    priority: Optional[str] = None
    due_date: Optional[datetime] = None
    depends_on: Optional[List[int]] = None
    is_milestone: Optional[bool] = None
    scheduled_start: Optional[datetime] = None
    scheduled_end: Optional[datetime] = None
    recurrence: Optional[str] = None
    student_kind: Optional[str] = None

class MeetingUpdate(BaseModel):
    title: Optional[str] = None
    content_text: Optional[str] = None
    conclusion: Optional[str] = None
    key_decisions: Optional[List[str]] = None
    next_steps: Optional[str] = None

MeetingDetail.model_rebuild()


def _todo_item(t: Todo, meeting_title: Optional[str] = None) -> "TodoItem":
    """统一构造 TodoItem，并实时附加情绪标签 + 建议。"""
    e = analyze_task_emotion(t)
    explicit_kind, public_notes = split_notes_meta(t.notes)
    student_kind = explicit_kind
    if not student_kind and t.scene == "student":
        student_kind = infer_student_kind(t.content, public_notes)
    try:
        deps = json.loads(t.depends_on) if t.depends_on else []
        deps = [int(x) for x in deps] if isinstance(deps, list) else []
    except Exception:
        deps = []
    return TodoItem(
        id=t.id, content=t.content, notes=public_notes, assignee=t.assignee, due_date=t.due_date,
        priority=t.priority, status=t.status, meeting_id=t.meeting_id, meeting_title=meeting_title,
        emotion_label=e["label"], emotion_advice=e["advice"],
        depends_on=deps, is_milestone=bool(t.is_milestone),
        scheduled_start=t.scheduled_start, scheduled_end=t.scheduled_end,
        recurrence=t.recurrence, scene=t.scene, student_kind=student_kind,
    )


def _next_due(dt: datetime, recurrence: str) -> datetime:
    """按重复规则推下一次时间。"""
    from datetime import timedelta
    if recurrence == "daily":
        return dt + timedelta(days=1)
    if recurrence == "weekly":
        return dt + timedelta(days=7)
    if recurrence == "monthly":
        import calendar
        m = dt.month - 1 + 1
        y = dt.year + m // 12
        m = m % 12 + 1
        day = min(dt.day, calendar.monthrange(y, m)[1])
        return dt.replace(year=y, month=m, day=day)
    return dt


# ============ Meetings ============

@router.get("/meetings", response_model=List[MeetingBrief], summary="列出我的会议/课堂")
async def list_meetings(
    limit: int = 20,
    scene: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    mq = select(Meeting).where(Meeting.tenant_id == tenant.id)
    scene_norm = _norm_scene(scene)
    if scene_norm:
        mq = mq.where(Meeting.scene == scene_norm)
    res = await db.execute(
        mq.order_by(desc(Meeting.created_at)).limit(limit)
    )
    items = res.scalars().all()
    out = []
    for m in items:
        s_res = await db.execute(select(func.count()).select_from(MeetingSummary)
                                  .where(MeetingSummary.meeting_id == m.id))
        t_res = await db.execute(select(func.count()).select_from(Todo)
                                  .where(Todo.meeting_id == m.id))
        k_res = await db.execute(select(KnowledgeEntry.source_type)
                                  .where(KnowledgeEntry.meeting_id == m.id)
                                  .limit(1))
        out.append(MeetingBrief(
            id=m.id, title=m.title, status=m.status,
            has_summary=(s_res.scalar() or 0) > 0,
            task_count=t_res.scalar() or 0,
            source_type=k_res.scalar_one_or_none() or ("lecture" if m.scene == "student" else "meeting"),
            created_at=m.created_at,
        ))
    return out


@router.get("/meetings/{meeting_id}", response_model=MeetingDetail, summary="会议详情（含纪要 + 任务）")
async def get_meeting(
    meeting_id: int,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    res = await db.execute(select(Meeting).where(
        Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    m = res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")

    s_res = await db.execute(select(MeetingSummary).where(MeetingSummary.meeting_id == m.id))
    s = s_res.scalar_one_or_none()

    t_res = await db.execute(select(Todo).where(Todo.meeting_id == m.id).order_by(Todo.id))
    tasks = [_todo_item(t, m.title) for t in t_res.scalars()]
    k_res = await db.execute(select(KnowledgeEntry.source_type)
                              .where(KnowledgeEntry.meeting_id == m.id)
                              .limit(1))
    source_type = k_res.scalar_one_or_none() or ("lecture" if m.scene == "student" else "meeting")

    participants = []
    try:
        participants = json.loads(m.participants or "[]")
    except Exception:
        pass

    return MeetingDetail(
        id=m.id, title=m.title, status=m.status,
        content_text=m.content_text,
        participants=participants,
        conclusion=s.conclusion if s else None,
        key_decisions=json.loads(s.key_decisions) if (s and s.key_decisions) else [],
        timeline=json.loads(s.timeline) if (s and s.timeline) else [],
        next_steps=s.next_steps if s else None,
        structure_chart=json.loads(s.structure_chart) if (s and s.structure_chart) else None,
        tasks=tasks,
        source_type=source_type,
        created_at=m.created_at,
    )


@router.delete("/meetings/{meeting_id}", summary="删除会议（含纪要和任务）")
async def delete_meeting(
    meeting_id: int,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    res = await db.execute(select(Meeting).where(
        Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    m = res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    await db.execute(delete(KnowledgeEntry).where(
        KnowledgeEntry.meeting_id == m.id,
        KnowledgeEntry.tenant_id == tenant.id,
    ))
    await db.delete(m)
    await db.commit()
    return {"ok": True}


@router.patch("/meetings/{meeting_id}", response_model=MeetingDetail, summary="编辑会议/课堂记录")
async def update_meeting(
    meeting_id: int,
    data: MeetingUpdate,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    res = await db.execute(select(Meeting).where(
        Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    m = res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")

    if data.title is not None:
        title = data.title.strip()
        if not title:
            raise HTTPException(status_code=400, detail="标题不能为空")
        m.title = title[:200]
        await db.execute(
            update(KnowledgeEntry)
            .where(KnowledgeEntry.meeting_id == m.id, KnowledgeEntry.tenant_id == tenant.id)
            .values(title=m.title)
        )
    if data.content_text is not None:
        m.content_text = data.content_text

    if data.conclusion is not None or data.key_decisions is not None or data.next_steps is not None:
        s_res = await db.execute(select(MeetingSummary).where(MeetingSummary.meeting_id == m.id))
        summary = s_res.scalar_one_or_none()
        if not summary:
            summary = MeetingSummary(meeting_id=m.id)
            db.add(summary)
        if data.conclusion is not None:
            summary.conclusion = data.conclusion
        if data.key_decisions is not None:
            summary.key_decisions = json.dumps([x for x in data.key_decisions if str(x).strip()], ensure_ascii=False)
        if data.next_steps is not None:
            summary.next_steps = data.next_steps

    m.updated_at = datetime.utcnow()
    await db.commit()
    return await get_meeting(meeting_id, db, tenant)


# ============ Tasks ============

@router.post("/tasks", response_model=TodoItem, summary="新建待办（可设日期/时间）")
async def create_task_api(
    data: TodoCreate,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    content = (data.content or "").strip()
    if not content:
        raise HTTPException(status_code=400, detail="任务内容不能为空")
    task_scene = _norm_scene(data.scene)
    if data.meeting_id:
        mr = await db.execute(select(Meeting).where(
            Meeting.id == data.meeting_id, Meeting.tenant_id == tenant.id))
        m = mr.scalar_one_or_none()
        if not m:
            raise HTTPException(status_code=404, detail="会议不存在")
        if m.scene:  # 关联会议的待办，场景跟随会议
            task_scene = m.scene
    t = Todo(
        tenant_id=tenant.id, meeting_id=data.meeting_id, content=content,
        notes=pack_notes_with_kind(data.notes, data.student_kind),
        assignee=(data.assignee or None), priority=data.priority or "medium",
        due_date=data.due_date, scheduled_start=data.scheduled_start, scheduled_end=data.scheduled_end,
        recurrence=data.recurrence or None, scene=task_scene,
    )
    db.add(t)
    await db.commit()
    await db.refresh(t)
    title = None
    if t.meeting_id:
        mr = await db.execute(select(Meeting.title).where(Meeting.id == t.meeting_id))
        title = mr.scalar_one_or_none()
    return _todo_item(t, title)


@router.get("/tasks", response_model=List[TodoItem], summary="列出所有任务/待办")
async def list_tasks(
    status: Optional[str] = None,
    assignee: Optional[str] = None,
    keyword: Optional[str] = None,
    scene: Optional[str] = None,
    limit: int = 50,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    q = select(Todo).where(Todo.tenant_id == tenant.id)
    scene_norm = _norm_scene(scene)
    if scene_norm:
        q = q.where(Todo.scene == scene_norm)
    if status:
        q = q.where(Todo.status == status)
    if assignee:
        q = q.where(Todo.assignee.ilike(f"%{assignee}%"))
    if keyword:
        like = f"%{keyword}%"
        q = q.where(or_(Todo.content.ilike(like), Todo.notes.ilike(like)))
    q = q.order_by(desc(Todo.created_at)).limit(limit)
    res = await db.execute(q)
    tasks = res.scalars().all()
    out = []
    for t in tasks:
        title = None
        if t.meeting_id:
            mr = await db.execute(select(Meeting.title).where(Meeting.id == t.meeting_id))
            title = mr.scalar_one_or_none()
        out.append(_todo_item(t, title))
    return out


@router.patch("/tasks/{task_id}", response_model=TodoItem, summary="更新任务状态/负责人/优先级")
async def update_task(
    task_id: int,
    data: TodoUpdate,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    res = await db.execute(select(Todo).where(Todo.id == task_id, Todo.tenant_id == tenant.id))
    t = res.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="任务不存在")
    if data.content is not None:
        content = data.content.strip()
        if not content:
            raise HTTPException(status_code=400, detail="任务内容不能为空")
        t.content = content
    if data.notes is not None or "student_kind" in data.model_fields_set:
        existing_kind, existing_notes = split_notes_meta(t.notes)
        next_kind = existing_kind
        if "student_kind" in data.model_fields_set:
            next_kind = normalize_student_kind(data.student_kind)
        next_notes = data.notes if data.notes is not None else existing_notes
        t.notes = pack_notes_with_kind(next_notes, next_kind)
    if data.status is not None:
        t.status = data.status
    if data.assignee is not None:
        t.assignee = data.assignee.strip() or None
    if data.priority is not None:
        t.priority = data.priority
    if "due_date" in data.model_fields_set:
        # 截止日被往后推 = 一次推迟（情绪信号）
        if data.due_date and t.due_date and data.due_date > t.due_date:
            t.postpone_count = (t.postpone_count or 0) + 1
        t.due_date = data.due_date
    if data.depends_on is not None:
        # 过滤自依赖，存为 JSON
        t.depends_on = json.dumps([int(x) for x in data.depends_on if int(x) != t.id])
    if data.is_milestone is not None:
        t.is_milestone = data.is_milestone
    if "scheduled_start" in data.model_fields_set:
        t.scheduled_start = data.scheduled_start
    if "scheduled_end" in data.model_fields_set:
        t.scheduled_end = data.scheduled_end
    if "recurrence" in data.model_fields_set:
        t.recurrence = data.recurrence or None
    t.updated_at = datetime.utcnow()

    # 重复待办：标记完成时自动生成下一次（保持 content/负责人/优先级/时段同步顺延）
    if data.status == "done" and t.recurrence and t.due_date:
        nd = _next_due(t.due_date, t.recurrence)
        shift = nd - t.due_date
        db.add(Todo(
            tenant_id=t.tenant_id, meeting_id=t.meeting_id, content=t.content,
            notes=t.notes,
            assignee=t.assignee, priority=t.priority, status="todo", due_date=nd,
            scheduled_start=(t.scheduled_start + shift) if t.scheduled_start else None,
            scheduled_end=(t.scheduled_end + shift) if t.scheduled_end else None,
            recurrence=t.recurrence, scene=t.scene,
        ))

    await db.commit()
    await db.refresh(t)
    title = None
    if t.meeting_id:
        mr = await db.execute(select(Meeting.title).where(Meeting.id == t.meeting_id))
        title = mr.scalar_one_or_none()
    return _todo_item(t, title)


@router.get("/emotion/summary", summary="情绪仪表盘聚合（覆盖全部任务）")
async def emotion_summary(
    scene: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    from app.services.emotion import summarize_tasks
    q = select(Todo).where(Todo.tenant_id == tenant.id)
    scene_norm = _norm_scene(scene)
    if scene_norm:
        q = q.where(Todo.scene == scene_norm)
    res = await db.execute(q)
    return summarize_tasks(res.scalars().all())


@router.get("/emotion/insight", summary="情绪仪表盘的 LLM 整体解读（DeepSeek）")
async def emotion_insight(
    scene: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    from app.services.emotion import analyze_emotion_llm
    q = select(Todo).where(Todo.tenant_id == tenant.id)
    scene_norm = _norm_scene(scene)
    if scene_norm:
        q = q.where(Todo.scene == scene_norm)
    res = await db.execute(q)
    data = await analyze_emotion_llm(res.scalars().all())
    return data or {"mood": "", "suggestions": []}


@router.get("/projects/gantt", summary="多项目甘特（关键路径 + 资源冲突）")
async def projects_gantt(
    scene: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    from types import SimpleNamespace
    from app.services.gantt import compute_project_gantt, cross_project_conflicts

    mq = select(Meeting).where(Meeting.tenant_id == tenant.id)
    scene_norm = _norm_scene(scene)
    if scene_norm:
        mq = mq.where(Meeting.scene == scene_norm)
    mres = await db.execute(mq.order_by(desc(Meeting.created_at)))
    projects = []
    for m in mres.scalars().all():
        tres = await db.execute(select(Todo).where(Todo.meeting_id == m.id).order_by(Todo.id))
        todos = list(tres.scalars().all())
        if not todos:
            continue
        adapted = []
        for t in todos:
            try:
                deps = json.loads(t.depends_on) if t.depends_on else []
            except Exception:
                deps = []
            if not isinstance(deps, list):
                deps = []
            adapted.append(SimpleNamespace(
                id=t.id, content=t.content, due_date=t.due_date, created_at=t.created_at,
                assignee=t.assignee, status=t.status, is_milestone=bool(t.is_milestone),
                depends_on=[int(x) for x in deps],
            ))
        g = compute_project_gantt(m.created_at, adapted)
        g["title"] = m.title
        g["meeting_id"] = m.id
        projects.append(g)
    return {"projects": projects, "cross_conflicts": cross_project_conflicts(projects)}


@router.get("/calendar", summary="日历：某天的待办时段块（飞书风格日视图）")
async def calendar_day(
    date: Optional[str] = Query(None, description="YYYY-MM-DD，默认今天"),
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    from datetime import time as _time, timedelta
    try:
        day = datetime.strptime(date, "%Y-%m-%d").date() if date else datetime.utcnow().date()
    except ValueError:
        raise HTTPException(status_code=400, detail="date 格式应为 YYYY-MM-DD")
    day_start = datetime.combine(day, _time.min)
    day_end = day_start + timedelta(days=1)

    rows = (await db.execute(select(Todo).where(Todo.tenant_id == tenant.id))).scalars().all()
    explicit, autos = [], []
    for t in rows:
        if t.scheduled_start and day_start <= t.scheduled_start < day_end:
            start = t.scheduled_start
            end = t.scheduled_end or (start + timedelta(hours=1))
            explicit.append((t, start, end))
        elif (not t.scheduled_start) and t.due_date and day_start <= t.due_date < day_end and t.status != "done":
            autos.append(t)

    blocks = []

    def add(t, start, end, auto):
        blocks.append({
            "id": t.id, "content": t.content, "meeting_id": t.meeting_id,
            "start": start.isoformat(), "end": end.isoformat(),
            "priority": t.priority, "status": t.status, "assignee": t.assignee, "auto": auto,
            "notes": split_notes_meta(t.notes)[1], "scene": t.scene,
            "student_kind": split_notes_meta(t.notes)[0] or (infer_student_kind(t.content, t.notes) if t.scene == "student" else None),
        })

    used = {s.hour for _, s, _ in explicit}
    for t, s, e in explicit:
        add(t, s, e, False)
    hour = 9
    prio = {"high": 0, "medium": 1, "low": 2}
    for t in sorted(autos, key=lambda x: (prio.get(x.priority, 1), x.id)):
        while hour in used and hour < 22:
            hour += 1
        s = datetime.combine(day, _time(min(hour, 22), 0))
        e = s + timedelta(hours=1)
        used.add(hour)
        add(t, s, e, True)
        hour += 1
    blocks.sort(key=lambda b: b["start"])
    return {"date": day.isoformat(), "blocks": blocks}


@router.delete("/tasks/{task_id}", summary="删除任务")
async def delete_task(
    task_id: int,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    res = await db.execute(select(Todo).where(Todo.id == task_id, Todo.tenant_id == tenant.id))
    t = res.scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="任务不存在")
    await db.delete(t)
    await db.commit()
    return {"ok": True}


# ============ 导出 ============

async def _payload_from_meeting(db: AsyncSession, m: Meeting) -> dict:
    s_res = await db.execute(select(MeetingSummary).where(MeetingSummary.meeting_id == m.id))
    s = s_res.scalar_one_or_none()
    t_res = await db.execute(select(Todo).where(Todo.meeting_id == m.id).order_by(Todo.id))
    tasks = list(t_res.scalars().all())
    return {
        "meeting": m, "summary": s, "tasks": tasks,
        "key_decisions": json.loads(s.key_decisions) if (s and s.key_decisions) else [],
        "timeline": json.loads(s.timeline) if (s and s.timeline) else [],
        "structure_chart": json.loads(s.structure_chart) if (s and s.structure_chart) else None,
    }


async def _build_meeting_payload(db: AsyncSession, tenant: Tenant, meeting_id: int) -> dict:
    res = await db.execute(select(Meeting).where(
        Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    m = res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    return await _payload_from_meeting(db, m)


def _to_opml(p: dict) -> str:
    """导出 OPML 2.0 大纲（可导入幕布 / XMind / MindManager 等）。"""
    from xml.sax.saxutils import quoteattr
    m = p["meeting"]
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<opml version="2.0">',
             f"<head><title>{_xml_text(m.title)}</title></head>", "<body>"]

    def node_xml(label: str, children: list, depth: int) -> None:
        pad = "  " * depth
        if children:
            lines.append(f"{pad}<outline text={quoteattr(label)}>")
            for c in children:
                clabel = _node_label(c)
                node_xml(clabel, c.get("children") or [], depth + 1)
            lines.append(f"{pad}</outline>")
        else:
            lines.append(f"{pad}<outline text={quoteattr(label)} />")

    chart = p["structure_chart"]
    if isinstance(chart, dict):
        node_xml(_node_label(chart) or m.title, chart.get("children") or [], 1)
    else:
        # 没有思维导图时，用纪要结构搭一个大纲
        s = p["summary"]
        root = []
        if s and s.conclusion:
            root.append({"label": "核心结论", "children": [{"label": s.conclusion}]})
        if p["key_decisions"]:
            root.append({"label": "关键决策", "children": [{"label": d} for d in p["key_decisions"]]})
        if p["tasks"]:
            root.append({"label": "任务清单", "children": [
                {"label": f"{t.content}（{t.assignee or '未分配'}，{t.due_date.strftime('%Y-%m-%d') if t.due_date else '未定'}）"}
                for t in p["tasks"]]})
        if p["timeline"]:
            root.append({"label": "时间线", "children": [
                {"label": f"{ev.get('time','')} {ev.get('event','')}"} for ev in p["timeline"]]})
        node_xml(m.title, root, 1)

    lines += ["</body>", "</opml>"]
    return "\n".join(lines)


def _node_label(node) -> str:
    if isinstance(node, str):
        return node.strip()
    if isinstance(node, dict):
        return str(node.get("label") or node.get("event") or node.get("content") or "").strip()
    return ""


def _xml_text(s) -> str:
    from xml.sax.saxutils import escape
    return escape(str(s or ""))


def _to_markdown(p: dict) -> str:
    m, s = p["meeting"], p["summary"]
    lines = [f"# {m.title}", "", f"日期：{m.created_at.strftime('%Y-%m-%d %H:%M')}", ""]
    if s and s.conclusion:
        lines += ["## 核心结论", "", s.conclusion, ""]
    if p["key_decisions"]:
        lines += ["## 关键决策", ""]
        for d in p["key_decisions"]:
            lines.append(f"- {d}")
        lines.append("")
    if p["tasks"]:
        lines += ["## 任务清单", "",
                  "| 任务 | 负责人 | 截止 | 优先级 | 状态 |",
                  "|------|--------|------|--------|------|"]
        prio_map = {"high": "🔴 高", "medium": "🟡 中", "low": "🟢 低"}
        for t in p["tasks"]:
            lines.append(f"| {t.content} | {t.assignee or '-'} | "
                         f"{t.due_date.strftime('%Y-%m-%d') if t.due_date else '-'} | "
                         f"{prio_map.get(t.priority, t.priority)} | {t.status} |")
        lines.append("")
    if p["timeline"]:
        lines += ["## 时间线", ""]
        for ev in p["timeline"]:
            t = ev.get("time", "")
            e = ev.get("event", "")
            d = ev.get("description", "")
            lines.append(f"- **{t}** {e}{('：' + d) if d else ''}")
        lines.append("")
    if s and s.next_steps:
        lines += ["## 下一步", "", s.next_steps, ""]
    if p["structure_chart"]:
        lines += ["## 知识图谱（JSON 树）", "", "```json",
                  json.dumps(p["structure_chart"], ensure_ascii=False, indent=2), "```", ""]
    if m.content_text:
        lines += ["## 原始内容", "", m.content_text, ""]
    return "\n".join(lines)


def _to_docx(p: dict) -> bytes:
    try:
        from docx import Document
        from docx.shared import Pt, RGBColor
    except ImportError:
        raise HTTPException(status_code=500, detail="python-docx 未安装，pip install python-docx")
    m, s = p["meeting"], p["summary"]
    doc = Document()
    doc.add_heading(m.title, 0)
    doc.add_paragraph(f"日期：{m.created_at.strftime('%Y-%m-%d %H:%M')}")

    if s and s.conclusion:
        doc.add_heading("核心结论", 1); doc.add_paragraph(s.conclusion)
    if p["key_decisions"]:
        doc.add_heading("关键决策", 1)
        for d in p["key_decisions"]:
            doc.add_paragraph(d, style="List Bullet")
    if p["tasks"]:
        doc.add_heading("任务清单", 1)
        table = doc.add_table(rows=1, cols=5)
        table.style = "Light Grid Accent 1"
        hdr = table.rows[0].cells
        hdr[0].text, hdr[1].text, hdr[2].text, hdr[3].text, hdr[4].text = "任务", "负责人", "截止", "优先级", "状态"
        for t in p["tasks"]:
            row = table.add_row().cells
            row[0].text = t.content
            row[1].text = t.assignee or "-"
            row[2].text = t.due_date.strftime("%Y-%m-%d") if t.due_date else "-"
            row[3].text = {"high": "高", "medium": "中", "low": "低"}.get(t.priority, t.priority)
            row[4].text = t.status
    if p["timeline"]:
        doc.add_heading("时间线", 1)
        for ev in p["timeline"]:
            doc.add_paragraph(f"{ev.get('time','')} - {ev.get('event','')}: {ev.get('description','')}",
                              style="List Bullet")
    if s and s.next_steps:
        doc.add_heading("下一步", 1); doc.add_paragraph(s.next_steps)
    if m.content_text:
        doc.add_heading("原始内容", 1); doc.add_paragraph(m.content_text)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _to_anki_tsv(p: dict) -> str:
    """生成 Anki 可导入的 TSV 格式：正面 \t 背面 \t 标签"""
    m, s = p["meeting"], p["summary"]
    tag = f"会意::{m.title.replace(' ', '_')}"
    rows = []
    if s and s.conclusion:
        rows.append(("会议结论是什么？", s.conclusion, tag))
    for d in p["key_decisions"]:
        rows.append((f"关于「{m.title}」的关键决策是？", d, tag))
    for t in p["tasks"]:
        front = f"「{m.title}」中，谁负责{t.content[:40]}？"
        back = f"{t.assignee or '未分配'}，截止日期 {t.due_date.strftime('%Y-%m-%d') if t.due_date else '未定'}，优先级 {t.priority}"
        rows.append((front, back, tag))
    for ev in p["timeline"]:
        time_str = ev.get("time", "?")
        rows.append((f"「{m.title}」{time_str} 发生了什么？",
                     f"{ev.get('event','')}\n{ev.get('description','')}", tag))
    if not rows:
        rows.append((m.title, "本次会议尚未生成纪要。", tag))
    return "#html:true\n" + "\n".join(f"{f}\t{b}\t{t}" for f, b, t in rows)


_ANKI_MODEL_ID = 1607392319  # 固定模型 ID，保证多次导出用同一卡片模型


def _anki_qa(p: dict):
    """生成 (正面, 背面) 问答对，供 .apkg 导出使用。"""
    m, s = p["meeting"], p["summary"]
    rows = []
    if s and s.conclusion:
        rows.append((f"「{m.title}」的会议结论是什么？", s.conclusion))
    for d in p["key_decisions"]:
        rows.append((f"关于「{m.title}」的关键决策是？", d))
    for t in p["tasks"]:
        back = f"{t.assignee or '未分配'}，截止 {t.due_date.strftime('%Y-%m-%d') if t.due_date else '未定'}，优先级 {t.priority}"
        rows.append((f"「{m.title}」中，谁负责{t.content[:40]}？", back))
    for ev in p["timeline"]:
        rows.append((f"「{m.title}」{ev.get('time', '?')} 发生了什么？",
                     f"{ev.get('event', '')} {ev.get('description', '')}".strip()))
    if not rows:
        rows.append((m.title, "本次会议尚未生成纪要。"))
    return rows


def _to_quizlet(p: dict) -> str:
    """Quizlet 导入文本：每行「术语<TAB>定义」，行间换行。Quizlet 无公开 API，靠粘贴导入。"""
    return "\n".join(f"{f}\t{b}" for f, b in _anki_qa(p))


def _to_apkg(p: dict) -> bytes:
    """导出可直接双击导入 Anki 的 .apkg 真包。"""
    try:
        import genanki
    except ImportError:
        raise HTTPException(status_code=500, detail="genanki 未安装，pip install genanki")
    import os
    import tempfile
    m = p["meeting"]
    model = genanki.Model(
        _ANKI_MODEL_ID, "会意问答卡",
        fields=[{"name": "Front"}, {"name": "Back"}],
        templates=[{"name": "Card 1", "qfmt": "{{Front}}", "afmt": '{{FrontSide}}<hr id="answer">{{Back}}'}],
    )
    deck = genanki.Deck(1_000_000_000 + (m.id or 0), f"会意::{m.title}")
    from html import escape as _esc
    for front, back in _anki_qa(p):
        deck.add_note(genanki.Note(model=model, fields=[_esc(str(front)), _esc(str(back)).replace("\n", "<br>")]))
    tmp = tempfile.NamedTemporaryFile(suffix=".apkg", delete=False)
    try:
        tmp.close()
        genanki.Package(deck).write_to_file(tmp.name)
        with open(tmp.name, "rb") as f:
            return f.read()
    finally:
        os.unlink(tmp.name)


_PDF_FONT = "STSong-Light"  # reportlab 内置中日韩 CID 字体，无需外部字体文件/系统依赖
_pdf_font_ready = False


def _ensure_pdf_font() -> None:
    global _pdf_font_ready
    if _pdf_font_ready:
        return
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    pdfmetrics.registerFont(UnicodeCIDFont(_PDF_FONT))
    _pdf_font_ready = True


def _to_pdf(p: dict) -> bytes:
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.lib import colors
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    except ImportError:
        raise HTTPException(status_code=500, detail="reportlab 未安装，pip install reportlab")
    _ensure_pdf_font()
    m, s = p["meeting"], p["summary"]

    title_style = ParagraphStyle("title", fontName=_PDF_FONT, fontSize=18, leading=24, spaceAfter=6)
    meta_style = ParagraphStyle("meta", fontName=_PDF_FONT, fontSize=9, leading=14, textColor=colors.grey, spaceAfter=10)
    h1_style = ParagraphStyle("h1", fontName=_PDF_FONT, fontSize=13, leading=18, spaceBefore=10, spaceAfter=4)
    body_style = ParagraphStyle("body", fontName=_PDF_FONT, fontSize=10.5, leading=16)
    bullet_style = ParagraphStyle("bullet", fontName=_PDF_FONT, fontSize=10.5, leading=16, leftIndent=12, bulletIndent=2)

    def esc(text) -> str:
        return (str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))

    story = [Paragraph(esc(m.title), title_style),
             Paragraph(f"日期：{m.created_at.strftime('%Y-%m-%d %H:%M')}", meta_style)]

    if s and s.conclusion:
        story += [Paragraph("核心结论", h1_style), Paragraph(esc(s.conclusion), body_style)]
    if p["key_decisions"]:
        story.append(Paragraph("关键决策", h1_style))
        for d in p["key_decisions"]:
            story.append(Paragraph("• " + esc(d), bullet_style))
    if p["tasks"]:
        story.append(Paragraph("任务清单", h1_style))
        prio_map = {"high": "高", "medium": "中", "low": "低"}
        head = ["任务", "负责人", "截止", "优先级", "状态"]
        rows = [[Paragraph(esc(h), body_style) for h in head]]
        for t in p["tasks"]:
            rows.append([
                Paragraph(esc(t.content), body_style),
                Paragraph(esc(t.assignee or "-"), body_style),
                Paragraph(t.due_date.strftime("%Y-%m-%d") if t.due_date else "-", body_style),
                Paragraph(prio_map.get(t.priority, t.priority), body_style),
                Paragraph(esc(t.status), body_style),
            ])
        table = Table(rows, colWidths=[70 * mm, 24 * mm, 26 * mm, 18 * mm, 22 * mm])
        table.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), _PDF_FONT),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#efe7d6")),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cdbfa3")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ]))
        story.append(table)
    if p["timeline"]:
        story.append(Paragraph("时间线", h1_style))
        for ev in p["timeline"]:
            line = f"{ev.get('time','')} {ev.get('event','')}"
            if ev.get("description"):
                line += "：" + ev["description"]
            story.append(Paragraph("• " + esc(line), bullet_style))
    if s and s.next_steps:
        story += [Paragraph("下一步", h1_style), Paragraph(esc(s.next_steps), body_style)]
    if m.content_text:
        story += [Paragraph("原始内容", h1_style), Paragraph(esc(m.content_text), body_style)]

    buf = io.BytesIO()
    SimpleDocTemplate(buf, pagesize=A4, title=m.title,
                      leftMargin=18 * mm, rightMargin=18 * mm,
                      topMargin=16 * mm, bottomMargin=16 * mm).build(story)
    return buf.getvalue()


def _to_pptx(p: dict) -> bytes:
    """导出 PPT：标题页 + 结论/决策/任务/时间线分页。"""
    try:
        from pptx import Presentation
    except ImportError:
        raise HTTPException(status_code=500, detail="python-pptx 未安装，pip install python-pptx")
    m, s = p["meeting"], p["summary"]
    prs = Presentation()
    cover = prs.slides.add_slide(prs.slide_layouts[0])
    cover.shapes.title.text = m.title
    try:
        cover.placeholders[1].text = f"会意纪要 · {m.created_at.strftime('%Y-%m-%d %H:%M')}"
    except Exception:
        pass

    def bullet_slide(heading, items):
        if not items:
            return
        sl = prs.slides.add_slide(prs.slide_layouts[1])
        sl.shapes.title.text = heading
        tf = sl.placeholders[1].text_frame
        tf.clear()
        for i, it in enumerate(items):
            para = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            para.text = str(it)

    if s and s.conclusion:
        bullet_slide("核心结论", [s.conclusion])
    bullet_slide("关键决策", p["key_decisions"])
    if p["tasks"]:
        bullet_slide("任务清单", [
            f"{t.content}（{t.assignee or '未分配'} / {t.due_date.strftime('%Y-%m-%d') if t.due_date else '未定'} / {t.priority}）"
            for t in p["tasks"]])
    if p["timeline"]:
        bullet_slide("时间线", [f"{ev.get('time','')} {ev.get('event','')}" for ev in p["timeline"]])

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


@router.get("/meetings/{meeting_id}/export", summary="导出会议（md / docx / pdf / pptx / opml / anki / quizlet）")
async def export_meeting(
    meeting_id: int,
    format: str = Query("md", regex="^(md|docx|anki|pdf|opml|apkg|quizlet|pptx)$"),
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    from urllib.parse import quote
    p = await _build_meeting_payload(db, tenant, meeting_id)
    # ASCII fallback 文件名（latin-1 安全），UTF-8 真实文件名走 RFC 5987
    ascii_name = f"meeting_{meeting_id}"
    real_name = "".join(c for c in p["meeting"].title if c not in '/\\:*?"<>|')[:80] or ascii_name

    def cd_header(ext: str) -> str:
        return f'attachment; filename="{ascii_name}.{ext}"; filename*=UTF-8\'\'{quote(real_name + "." + ext)}'

    if format == "md":
        content = _to_markdown(p)
        return PlainTextResponse(content, headers={"Content-Disposition": cd_header("md")})
    elif format == "docx":
        data = _to_docx(p)
        return StreamingResponse(io.BytesIO(data),
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            headers={"Content-Disposition": cd_header("docx")})
    elif format == "anki":
        content = _to_anki_tsv(p)
        return PlainTextResponse(content, headers={"Content-Disposition": cd_header("txt")})
    elif format == "pdf":
        data = _to_pdf(p)
        return StreamingResponse(io.BytesIO(data), media_type="application/pdf",
            headers={"Content-Disposition": cd_header("pdf")})
    elif format == "opml":
        content = _to_opml(p)
        return PlainTextResponse(content, media_type="text/x-opml; charset=utf-8",
            headers={"Content-Disposition": cd_header("opml")})
    elif format == "apkg":
        data = _to_apkg(p)
        return StreamingResponse(io.BytesIO(data), media_type="application/octet-stream",
            headers={"Content-Disposition": cd_header("apkg")})
    elif format == "quizlet":
        content = _to_quizlet(p)
        return PlainTextResponse(content, headers={"Content-Disposition": cd_header("txt")})
    elif format == "pptx":
        data = _to_pptx(p)
        return StreamingResponse(io.BytesIO(data),
            media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            headers={"Content-Disposition": cd_header("pptx")})


# ============ 公开分享 ============

@router.post("/meetings/{meeting_id}/share", summary="生成/获取公开只读分享链接")
async def create_share_link(
    meeting_id: int,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    res = await db.execute(select(Meeting).where(
        Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    m = res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    if not m.share_token:
        m.share_token = secrets.token_urlsafe(12)
        await db.commit()
        await db.refresh(m)
    return {"token": m.share_token, "path": f"{settings.API_PREFIX}/share/{m.share_token}"}


@router.delete("/meetings/{meeting_id}/share", summary="关闭分享链接")
async def revoke_share_link(
    meeting_id: int,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    res = await db.execute(select(Meeting).where(
        Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    m = res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    m.share_token = None
    await db.commit()
    return {"ok": True}


class PushRequest(BaseModel):
    platform: str  # feishu | dingtalk


@router.post("/meetings/{meeting_id}/push", summary="把纪要推送到群（飞书 / 钉钉机器人）")
async def push_meeting(
    meeting_id: int,
    data: PushRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    if data.platform not in ("feishu", "dingtalk"):
        raise HTTPException(status_code=400, detail="platform 须为 feishu 或 dingtalk")
    res = await db.execute(select(Meeting).where(
        Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    m = res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    if not m.share_token:
        m.share_token = secrets.token_urlsafe(12)
        await db.commit()
        await db.refresh(m)
    p = await _payload_from_meeting(db, m)
    from app.services.notify import build_meeting_text, send_feishu, send_dingtalk
    share_url = str(request.base_url).rstrip("/") + f"{settings.API_PREFIX}/share/{m.share_token}"
    text = build_meeting_text(p, share_url)
    try:
        if data.platform == "feishu":
            await send_feishu(text)
        else:
            await send_dingtalk(text)
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))
    return {"ok": True, "platform": data.platform}


@router.get("/share/{token}", response_class=HTMLResponse, summary="公开只读查看（免鉴权）")
async def view_shared(token: str, db: AsyncSession = Depends(get_db)):
    res = await db.execute(select(Meeting).where(Meeting.share_token == token))
    m = res.scalar_one_or_none()
    if not m:
        raise HTTPException(status_code=404, detail="链接无效或已关闭")
    p = await _payload_from_meeting(db, m)
    return HTMLResponse(_share_html(p))


def _share_html(p: dict) -> str:
    m, s = p["meeting"], p["summary"]
    e = _xml_text
    parts = [
        "<!DOCTYPE html><html lang=\"zh\"><head><meta charset=\"utf-8\">",
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
        "<meta name=\"robots\" content=\"noindex\">",
        f"<title>{e(m.title)}</title>",
        "<style>body{font-family:system-ui,-apple-system,'PingFang SC',sans-serif;max-width:760px;margin:0 auto;padding:24px;color:#2b2b2b;background:#fbf8f0;line-height:1.7}"
        "h1{font-size:22px;margin:0 0 4px}.meta{color:#8a7a5a;font-size:13px;margin-bottom:20px}"
        "h2{font-size:16px;margin:22px 0 8px;border-left:3px solid #b08a4f;padding-left:8px}"
        "table{width:100%;border-collapse:collapse;font-size:14px}th,td{border:1px solid #cdbfa3;padding:6px 8px;text-align:left}"
        "th{background:#efe7d6}ul{padding-left:20px}.foot{margin-top:28px;color:#a99;font-size:12px;text-align:center}</style>",
        "</head><body>",
        f"<h1>{e(m.title)}</h1>",
        f"<div class=\"meta\">{e(m.created_at.strftime('%Y-%m-%d %H:%M'))} · 只读分享</div>",
    ]
    if s and s.conclusion:
        parts += ["<h2>核心结论</h2>", f"<p>{e(s.conclusion)}</p>"]
    if p["key_decisions"]:
        parts.append("<h2>关键决策</h2><ul>")
        parts += [f"<li>{e(d)}</li>" for d in p["key_decisions"]]
        parts.append("</ul>")
    if p["tasks"]:
        parts.append("<h2>任务清单</h2><table><tr><th>任务</th><th>负责人</th><th>截止</th><th>状态</th></tr>")
        for t in p["tasks"]:
            due = t.due_date.strftime("%Y-%m-%d") if t.due_date else "-"
            parts.append(f"<tr><td>{e(t.content)}</td><td>{e(t.assignee or '-')}</td><td>{e(due)}</td><td>{e(t.status)}</td></tr>")
        parts.append("</table>")
    if p["timeline"]:
        parts.append("<h2>时间线</h2><ul>")
        parts += [f"<li>{e(ev.get('time',''))} {e(ev.get('event',''))}</li>" for ev in p["timeline"]]
        parts.append("</ul>")
    if s and s.next_steps:
        parts += ["<h2>下一步</h2>", f"<p>{e(s.next_steps)}</p>"]
    parts += ["<div class=\"foot\">由会意 AI 生成 · 仅供查看</div>", "</body></html>"]
    return "".join(parts)
