"""Helpers for student-side calendar item metadata stored in Todo.notes."""
from typing import Optional, Tuple


STUDENT_KIND_VALUES = {
    "interview",
    "interview_improvement",
    "assignment",
    "plan",
    "task",
    "research_reading",
    "research_action",
    "research_writing",
    "research_report",
}
STUDENT_KIND_LABELS = {
    "interview": "面试时间",
    "interview_improvement": "提升计划",
    "assignment": "课程作业",
    "plan": "复习计划",
    "task": "普通任务",
    "research_reading": "阅读计划",
    "research_action": "研究动作",
    "research_writing": "写作动作",
    "research_report": "待汇报",
}

_META_PREFIX = "<!--huiyi:student_kind="
_META_SUFFIX = "-->"


def normalize_student_kind(value: Optional[str]) -> Optional[str]:
    kind = (value or "").strip().lower()
    aliases = {
        "homework": "assignment",
        "coursework": "assignment",
        "review": "plan",
        "study_plan": "plan",
        "study-plan": "plan",
        "todo": "task",
        "normal": "task",
        "ordinary": "task",
        "interview_training": "interview_improvement",
        "interview-improvement": "interview_improvement",
        "improvement": "interview_improvement",
        "reading": "research_reading",
        "literature_reading": "research_reading",
        "paper_reading": "research_reading",
        "research": "research_action",
        "research-task": "research_action",
        "research_task": "research_action",
        "writing": "research_writing",
        "citation": "research_writing",
        "report": "research_report",
    }
    kind = aliases.get(kind, kind)
    return kind if kind in STUDENT_KIND_VALUES else None


def student_kind_label(kind: Optional[str]) -> str:
    return STUDENT_KIND_LABELS.get(normalize_student_kind(kind) or "", "普通任务")


def split_notes_meta(raw: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    text = raw or ""
    if text.startswith(_META_PREFIX):
        end = text.find(_META_SUFFIX)
        if end >= 0:
            kind = normalize_student_kind(text[len(_META_PREFIX):end])
            rest = text[end + len(_META_SUFFIX):]
            if rest.startswith("\r\n"):
                rest = rest[2:]
            elif rest.startswith("\n"):
                rest = rest[1:]
            return kind, rest.strip() or None
    return None, text.strip() or None


def pack_notes_with_kind(notes: Optional[str], student_kind: Optional[str]) -> Optional[str]:
    kind = normalize_student_kind(student_kind)
    _, clean_notes = split_notes_meta(notes)
    if not kind:
        return clean_notes
    meta = f"{_META_PREFIX}{kind}{_META_SUFFIX}"
    return f"{meta}\n{clean_notes}" if clean_notes else meta


def infer_student_kind(content: Optional[str] = "", notes: Optional[str] = "",
                       fallback: Optional[str] = None) -> Optional[str]:
    explicit, public_notes = split_notes_meta(notes)
    if explicit:
        return explicit
    text = f"{content or ''} {public_notes or ''}".lower()
    if any(k in text for k in ("待汇报", "组会", "汇报", "presentation", "seminar")):
        return "research_report"
    if any(k in text for k in ("综述", "写作", "引用", "参考文献", "literature review", "citation")):
        return "research_writing"
    if any(k in text for k in ("文献", "论文", "精读", "读书笔记", "paper", "literature")):
        return "research_reading"
    if any(k in text for k in ("复现", "实验", "数据", "检索", "研究问题", "方法", "research")):
        return "research_action"
    if any(k in text for k in ("能力项", "当前问题", "改进动作", "提升", "训练", "练习", "star")):
        return "interview_improvement"
    if any(k in text for k in ("面试", "jd", "岗位", "offer", "一面", "二面", "hr", "笔试")):
        return "interview"
    if any(k in text for k in ("作业", "assignment", "homework", "课程", "课堂", "考试", "习题")):
        return "assignment"
    if any(k in text for k in ("复习", "计划", "训练", "练习", "review", "study plan")):
        return "plan"
    return normalize_student_kind(fallback) or ("task" if text.strip() else None)
