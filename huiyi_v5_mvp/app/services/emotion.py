"""待办情绪规则引擎（v1）。

设计取舍（来自产品 spec）：
- 不做大模型情感分析，先用规则覆盖 80% 场景；好用了再升级。
- 纯函数、实时计算、不落库，避免污染数据。
- 行为信号优先于文本信号（推迟/逾期/赶 due 比情绪词更可靠）。
- 每个标签都附「下一步行动」，让用户感到被支持，而不是被评判。

输入信号（数据输入规范见 docs/情感数据输入规范.md）：
  content / status / due_date / created_at / updated_at / priority / postpone_count
"""
from __future__ import annotations

import json as _json
import logging
from datetime import datetime
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

# 紧迫度建议（中性、可执行、不评判）
ADVICE = {
    "overdue": "已逾期，尽快处理或调整截止日。",
    "today": "临近到期（1 天内），尽快安排处理。",
    "near": "临近截止，建议预留一段专注时段优先处理。",
    "postpone": "已多次推迟。要么拆成更小的一步，要么重新评估它的优先级。",
}

_DAY = 86400.0


def analyze_task_emotion(task: Any, now: Optional[datetime] = None) -> Dict[str, Optional[str]]:
    """返回 {"label": str|None, "advice": str|None}。
    label ∈ {紧急, 较紧迫, 易拖延} 表示「紧迫度」；None 表示常规、UI 不必标注。
    只用行为信号（逾期 / 临近截止 / 被推迟次数），不再做情绪词判断。"""
    now = now or datetime.utcnow()
    status = getattr(task, "status", "todo")
    if status == "done":
        return {"label": None, "advice": None}

    due = getattr(task, "due_date", None)
    priority = getattr(task, "priority", "medium")
    postpone = getattr(task, "postpone_count", 0) or 0

    if due and due < now:
        return {"label": "紧急", "advice": ADVICE["overdue"]}
    days = (due - now).total_seconds() / _DAY if due else None
    if days is not None and 0 <= days <= 1:
        return {"label": "紧急", "advice": ADVICE["today"]}
    if postpone >= 2:
        return {"label": "易拖延", "advice": ADVICE["postpone"]}
    if days is not None and (0 <= days <= 3 or (priority == "high" and 0 <= days <= 5)):
        return {"label": "较紧迫", "advice": ADVICE["near"]}

    return {"label": None, "advice": None}


# 情绪仪表盘聚合（服务端，覆盖租户全部任务）。与前端聚合口径一致。
_LABEL_RANK = {"紧急": 0, "较紧迫": 1, "易拖延": 2, "中性": 3}
_PRIO_RANK = {"high": 0, "medium": 1, "low": 2}


def summarize_tasks(tasks: Any, now: Optional[datetime] = None) -> Dict[str, Any]:
    """聚合一组任务的情绪分布 / 未来 4 周到期压力 / 密集期 / 今日推荐。"""
    now = now or datetime.utcnow()
    open_tasks = [t for t in (tasks or []) if getattr(t, "status", "todo") != "done"]

    labeled = [(t, analyze_task_emotion(t, now)["label"] or "中性") for t in open_tasks]
    counts: Dict[str, int] = {}
    for _, lab in labeled:
        counts[lab] = counts.get(lab, 0) + 1

    weeks = [0, 0, 0, 0]
    for t in open_tasks:
        due = getattr(t, "due_date", None)
        if not due:
            continue
        days = int((due - now).total_seconds() // _DAY)
        if 0 <= days < 28:
            weeks[days // 7] += 1
    in7 = weeks[0]

    def due_ts(t):
        due = getattr(t, "due_date", None)
        return due.timestamp() if due else float("inf")

    def urgent_group(t):
        due = getattr(t, "due_date", None)
        if not due:
            return 1
        return 0 if (due - now).total_seconds() / _DAY <= 7 else 1

    ranked = sorted(
        labeled,
        key=lambda item: (
            urgent_group(item[0]),
            _PRIO_RANK.get(getattr(item[0], "priority", "medium"), 1),
            _LABEL_RANK.get(item[1], 1),
            due_ts(item[0]),
        ),
    )

    pick = None
    if ranked:
        t, lab = ranked[0]
        pick = {
            "id": getattr(t, "id", None),
            "content": getattr(t, "content", None),
            "emotion_label": lab,
            "emotion_advice": analyze_task_emotion(t, now)["advice"],
            "due_date": getattr(t, "due_date", None),
            "priority": getattr(t, "priority", None),
            "meeting_id": getattr(t, "meeting_id", None),
        }

    return {
        "open_count": len(open_tasks),
        "counts": counts,
        "weeks": weeks,
        "in7": in7,
        "dense": in7 >= 4,
        "pick": pick,
    }


async def analyze_emotion_llm(tasks: Any, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """用 DeepSeek 对全部未完成任务做一次整体情绪解读（仅仪表盘用，批量一次调用）。

    返回 {"mood": str, "suggestions": [str]} 或 None（无任务/无 key/失败时优雅降级）。
    """
    from app.config import settings
    open_tasks = [t for t in (tasks or []) if getattr(t, "status", "todo") != "done"]
    if not open_tasks:
        return None
    if settings.MOCK_AI:
        return {"mood": "本地演示：整体节奏平稳，有几项临近截止，注意优先处理。",
                "suggestions": ["先做最小的下一步", "给高压任务预留专注时段", "把非关键项主动顺延"]}
    if not settings.DEEPSEEK_API_KEY:
        return None

    now = now or datetime.utcnow()
    lines = []
    for t in open_tasks[:40]:
        due = getattr(t, "due_date", None)
        lines.append(
            f"- {(getattr(t, 'content', '') or '')[:50]}｜状态{getattr(t, 'status', '')}"
            f"｜优先级{getattr(t, 'priority', '')}｜截止{due.strftime('%Y-%m-%d') if due else '无'}"
            f"｜已推迟{getattr(t, 'postpone_count', 0) or 0}次")
    system = ("你是关怀型的任务情绪教练。根据用户的待办（关注截止压力、推迟次数、优先级密度），"
              "判断当前整体情绪状态，给出温暖、可执行、不评判的建议。"
              '只输出 JSON：{"mood":"一段话整体情绪解读，60字内","suggestions":["建议1","建议2","建议3"]}')
    try:
        from app.services.llm_deepseek import DeepSeekProvider
        prov = DeepSeekProvider()
        if not prov.client:
            return None
        resp = await prov.client.chat.completions.create(
            model=prov.model,
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": "待办列表：\n" + "\n".join(lines)}],
            response_format={"type": "json_object"},
            temperature=0.5, max_tokens=500,
        )
        data = _json.loads(resp.choices[0].message.content)
        mood = str(data.get("mood", "")).strip()
        suggestions = [str(s) for s in (data.get("suggestions") or [])][:5]
        if not mood and not suggestions:
            return None
        return {"mood": mood, "suggestions": suggestions}
    except Exception as e:
        logger.warning("emotion_llm_failed err=%s", e)
        return None
