"""多项目甘特 + 关键路径（CPM 最长路径）+ 资源冲突计算。

「会议即项目」：每个会议/课堂是一个项目，任务按 meeting 归组。
依赖只在同一项目内的任务之间（depends_on 存前置任务 id）。
没有显式工期，用 created_at→due_date 的天数近似；里程碑工期记 0。
关键路径 = 依赖 DAG 上的最长（按工期累计）路径。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

_DAY = 86400.0


def _whole_days(a: datetime, b: datetime) -> int:
    return max(1, int((b - a).total_seconds() // _DAY))


def _toposort(ids: List[int], preds: Dict[int, List[int]]) -> List[int]:
    """Kahn 拓扑排序；遇到环时把剩余节点按原序追加（容错，不崩）。"""
    indeg = {i: 0 for i in ids}
    succ: Dict[int, List[int]] = {i: [] for i in ids}
    for i in ids:
        for p in preds.get(i, []):
            if p in indeg:
                indeg[i] += 1
                succ[p].append(i)
    queue = [i for i in ids if indeg[i] == 0]
    order: List[int] = []
    while queue:
        n = queue.pop(0)
        order.append(n)
        for s in succ[n]:
            indeg[s] -= 1
            if indeg[s] == 0:
                queue.append(s)
    if len(order) < len(ids):  # 环：剩余节点补到末尾
        order += [i for i in ids if i not in set(order)]
    return order


def compute_project_gantt(meeting_date: datetime, tasks: List[Any], now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    by_id = {t.id: t for t in tasks}

    def duration(t) -> int:
        if getattr(t, "is_milestone", False):
            return 0
        due = getattr(t, "due_date", None)
        created = getattr(t, "created_at", None) or meeting_date
        if due and created and due > created:
            return _whole_days(created, due)
        return 1

    dur = {t.id: duration(t) for t in tasks}
    preds = {
        t.id: [d for d in (getattr(t, "depends_on", None) or []) if d in by_id and d != t.id]
        for t in tasks
    }
    order = _toposort([t.id for t in tasks], preds)

    ES: Dict[int, int] = {}
    EF: Dict[int, int] = {}
    chosen_pred: Dict[int, Optional[int]] = {}
    for tid in order:
        best, bp = 0, None
        for p in preds[tid]:
            if EF.get(p, 0) > best:
                best, bp = EF[p], p
        ES[tid] = best
        EF[tid] = best + dur[tid]
        chosen_pred[tid] = bp

    critical = set()
    if EF:
        end = max(EF, key=lambda k: EF[k])
        cur: Optional[int] = end
        while cur is not None:
            critical.add(cur)
            cur = chosen_pred.get(cur)
        # 单点且无依赖也算关键（避免空高亮误导）；若只有 1 个任务则它是关键
    schedule: Dict[int, Dict[str, Any]] = {}
    for t in tasks:
        start = meeting_date + timedelta(days=ES[t.id])
        end = start + timedelta(days=dur[t.id])
        schedule[t.id] = {
            "id": t.id,
            "content": getattr(t, "content", ""),
            "assignee": getattr(t, "assignee", None),
            "status": getattr(t, "status", "todo"),
            "start": start,
            "end": end,
            "duration": dur[t.id],
            "critical": t.id in critical,
            "milestone": bool(getattr(t, "is_milestone", False)),
            "depends_on": preds[t.id],
        }

    return {
        "schedule": schedule,
        "order": order,
        "critical": sorted(critical),
        "conflicts": detect_conflicts(schedule),
    }


def detect_conflicts(schedule: Dict[int, Dict[str, Any]], project_name: Optional[str] = None) -> List[Dict[str, Any]]:
    """同一负责人时间区间重叠 = 资源冲突。返回冲突对。"""
    by_assignee: Dict[str, List[Dict[str, Any]]] = {}
    for item in schedule.values():
        a = (item.get("assignee") or "").strip()
        if not a or item["milestone"]:
            continue
        by_assignee.setdefault(a, []).append(item)
    conflicts = []
    for a, items in by_assignee.items():
        items = sorted(items, key=lambda x: x["start"])
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if items[j]["start"] < items[i]["end"]:  # 重叠
                    conflicts.append({
                        "assignee": a,
                        "a": items[i]["content"],
                        "b": items[j]["content"],
                        "project": project_name,
                    })
    return conflicts


def cross_project_conflicts(projects: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """跨项目：同一负责人在不同项目里的任务时间重叠。"""
    intervals: Dict[str, List[Dict[str, Any]]] = {}
    for proj in projects:
        for item in proj["schedule"].values():
            a = (item.get("assignee") or "").strip()
            if not a or item["milestone"]:
                continue
            intervals.setdefault(a, []).append({**item, "project": proj["title"]})
    out = []
    for a, items in intervals.items():
        items = sorted(items, key=lambda x: x["start"])
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if items[i]["project"] == items[j]["project"]:
                    continue  # 同项目冲突已在项目内报过
                if items[j]["start"] < items[i]["end"]:
                    out.append({
                        "assignee": a,
                        "a": f'{items[i]["project"]}：{items[i]["content"]}',
                        "b": f'{items[j]["project"]}：{items[j]["content"]}',
                    })
    return out
