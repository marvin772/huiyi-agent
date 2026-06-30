"""Agent orchestration for Office generation.

Doubao Seed drafts structured content only. Local officegen renders real files.
"""
from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

OFFICE_FORMATS = {"pptx", "docx", "xlsx"}


class OfficeAgentError(Exception):
    pass


def _clean_format(value: str) -> str:
    fmt = str(value or "").strip().lower()
    if fmt not in OFFICE_FORMATS:
        raise OfficeAgentError("format 必须是 pptx/docx/xlsx")
    return fmt


def _text(value: Any, limit: int = 800) -> str:
    return str(value or "").replace("\x00", " ").strip()[:limit]


def _list_text(value: Any, limit: int = 12, item_limit: int = 180) -> list[str]:
    if isinstance(value, str):
        value = [x.strip() for x in value.replace("\r", "\n").split("\n") if x.strip()]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("title") or item.get("heading") or item.get("content") or item.get("text")
        txt = _text(item, item_limit)
        if txt:
            out.append(txt)
        if len(out) >= limit:
            break
    return out


def _parse_jsonish(content: str) -> dict[str, Any]:
    text = (content or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except Exception as e:
        raise OfficeAgentError(f"Seed 返回内容不是有效 JSON：{e}")
    if not isinstance(data, dict):
        raise OfficeAgentError("Seed 返回 JSON 必须是对象")
    return data


def _source_outline(source_items: list[dict[str, Any]], limit: int = 8) -> list[str]:
    out: list[str] = []
    for item in source_items[:limit]:
        title = _text(item.get("title"), 80)
        if title:
            out.append(title)
    return out


def _base_outline(request_spec: dict[str, Any], source_items: list[dict[str, Any]], limit: int = 8) -> list[str]:
    outline = _list_text(request_spec.get("outline"), limit=limit)
    if outline:
        return outline
    outline = _source_outline(source_items, limit=limit)
    if outline:
        return outline
    return ["背景与目标", "核心内容", "数据与证据", "行动计划", "总结"]


def fallback_office_spec(format_: str, request_spec: dict[str, Any], source_items: list[dict[str, Any]]) -> dict[str, Any]:
    fmt = _clean_format(format_)
    topic = _text(request_spec.get("topic") or "会意 Office 文件", 120)
    outline = _base_outline(request_spec, source_items, limit=10)
    natural = _text(
        request_spec.get("natural_language") or request_spec.get("extra_notes") or "基于会意知识库和用户补充资料生成。",
        1200,
    )
    spec: dict[str, Any] = {
        "format": fmt,
        "topic": topic,
        "natural_language": natural,
        "outline": outline,
        "page_count": max(1, min(60, int(request_spec.get("page_count") or 6))),
        "palette": _text(request_spec.get("palette") or "teal", 40),
        "template_name": _text(request_spec.get("template_name"), 120),
        "font": _text(request_spec.get("font") or "Arial", 40),
        "references": [f"S{i + 1} {x.get('title') or '来源'}" for i, x in enumerate(source_items[:10])],
    }
    if fmt == "pptx":
        spec.update({
            "layouts": ["title", "catalog", "body", "chart", "flow", "summary"],
            "slides": [
                {"layout": "body", "title": item.get("title") or h, "bullets": _list_text(item.get("key_points"), limit=4) or [_text(item.get("summary"), 180)]}
                for h, item in zip(outline, source_items[: len(outline)])
            ],
            "chart_type": "bar",
            "chart_data": [{"label": h[:20], "value": i + 1} for i, h in enumerate(outline[:6])],
            "flow_steps": outline[:5],
        })
    elif fmt == "docx":
        sections = []
        for h in outline[:12]:
            sections.append({
                "heading": h,
                "paragraphs": [f"围绕“{h}”整理已有材料与可执行结论。"],
                "bullets": [],
            })
        spec["sections"] = sections
        spec["table"] = [["来源", "摘要"], *[[x.get("title") or "来源", _text(x.get("summary"), 180)] for x in source_items[:8]]]
    else:
        rows = [["项目", "数值", "状态"]]
        rows.extend([[h, (i + 1) * 10, "进行中"] for i, h in enumerate(outline[:8])])
        spec["sheets"] = [
            {"name": "总览", "rows": rows},
            {"name": "来源", "rows": [["来源", "摘要"], *[[x.get("title") or "来源", _text(x.get("summary"), 180)] for x in source_items[:20]]]},
        ]
    return sanitize_office_spec(spec, fmt, request_spec, source_items)


def _clean_chart_data(value: Any) -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for row in rows[:12]:
        if isinstance(row, dict):
            label = _text(row.get("label") or row.get("name") or row.get("category"), 40)
            raw_value = row.get("value") or row.get("amount") or row.get("count") or 0
        elif isinstance(row, (list, tuple)) and len(row) >= 2:
            label, raw_value = _text(row[0], 40), row[1]
        else:
            continue
        try:
            value_num = float(raw_value)
        except (TypeError, ValueError):
            value_num = 0
        if label:
            out.append({"label": label, "value": value_num})
    return out


def _clean_sections(value: Any, outline: list[str]) -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(rows[:24]):
        item = item if isinstance(item, dict) else {"heading": item}
        heading = _text(item.get("heading") or item.get("title") or (outline[idx] if idx < len(outline) else f"章节 {idx + 1}"), 100)
        out.append({
            "heading": heading,
            "paragraphs": _list_text(item.get("paragraphs"), limit=8, item_limit=700),
            "bullets": _list_text(item.get("bullets"), limit=8, item_limit=220),
        })
    return out


def _clean_sheets(value: Any, outline: list[str]) -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    out: list[dict[str, Any]] = []
    for idx, sheet in enumerate(rows[:12]):
        if not isinstance(sheet, dict):
            continue
        name = _text(sheet.get("name") or f"Sheet{idx + 1}", 31) or f"Sheet{idx + 1}"
        table = sheet.get("rows") if isinstance(sheet.get("rows"), list) else []
        clean_rows = []
        for row in table[:200]:
            if isinstance(row, (list, tuple)):
                clean_rows.append([_text(cell, 240) if not isinstance(cell, (int, float)) else cell for cell in list(row)[:30]])
        if clean_rows:
            out.append({"name": name, "rows": clean_rows})
    if not out:
        out = [{"name": "总览", "rows": [["项目", "数值", "状态"], *[[h, (i + 1) * 10, "进行中"] for i, h in enumerate(outline[:8])]]}]
    return out


def sanitize_office_spec(raw: dict[str, Any], format_: str, request_spec: dict[str, Any], source_items: list[dict[str, Any]]) -> dict[str, Any]:
    fmt = _clean_format(raw.get("format") or format_)
    topic = _text(raw.get("topic") or request_spec.get("topic") or "会意 Office 文件", 120)
    outline = _list_text(raw.get("outline"), limit=30) or _base_outline(request_spec, source_items, limit=12)
    spec: dict[str, Any] = {
        "format": fmt,
        "topic": topic,
        "natural_language": _text(raw.get("natural_language") or request_spec.get("natural_language") or request_spec.get("extra_notes"), 4000),
        "outline": outline,
        "page_count": max(1, min(60, int(raw.get("page_count") or request_spec.get("page_count") or 6))),
        "palette": _text(raw.get("palette") or request_spec.get("palette") or "teal", 40),
        "template_name": _text(raw.get("template_name") or request_spec.get("template_name"), 120),
        "font": _text(raw.get("font") or request_spec.get("font") or "Arial", 40),
        "references": _list_text(raw.get("references"), limit=20, item_limit=240) or [f"S{i + 1} {x.get('title') or '来源'}" for i, x in enumerate(source_items[:10])],
    }
    if fmt == "pptx":
        spec["layouts"] = _list_text(raw.get("layouts"), limit=60, item_limit=40) or ["title", "catalog", "body", "chart", "flow", "summary"]
        slides = raw.get("slides") if isinstance(raw.get("slides"), list) else []
        spec["slides"] = [
            {
                "layout": _text(s.get("layout") or "body", 40),
                "title": _text(s.get("title") or f"第 {i + 1} 页", 100),
                "bullets": _list_text(s.get("bullets"), limit=7, item_limit=220),
                "speaker_notes": _text(s.get("speaker_notes") or s.get("notes"), 600),
                "chart_type": _text(s.get("chart_type") or s.get("chart"), 30),
                "chart_data": _clean_chart_data(s.get("chart_data") or s.get("data")),
                "flow_steps": _list_text(s.get("flow_steps"), limit=6, item_limit=80),
            }
            for i, s in enumerate(slides[:60]) if isinstance(s, dict)
        ]
        spec["chart_type"] = _text(raw.get("chart_type") or "bar", 30)
        spec["chart_data"] = _clean_chart_data(raw.get("chart_data")) or [{"label": h[:20], "value": i + 1} for i, h in enumerate(outline[:6])]
        spec["flow_steps"] = _list_text(raw.get("flow_steps"), limit=6, item_limit=80) or outline[:5]
    elif fmt == "docx":
        spec["sections"] = _clean_sections(raw.get("sections"), outline)
        spec["table"] = raw.get("table") if isinstance(raw.get("table"), list) else []
    else:
        spec["sheets"] = _clean_sheets(raw.get("sheets"), outline)
        spec["chart_type"] = _text(raw.get("chart_type") or "bar", 30)
    return spec


class OfficeSeedProvider:
    def __init__(self):
        self.app_key = settings.DOUBAO_SEED_APP_KEY
        self.access_key = settings.DOUBAO_SEED_ACCESS_KEY
        self.api_key = settings.DOUBAO_SEED_API_KEY
        self.resource_id = settings.DOUBAO_SEED_RESOURCE_ID
        self.base_url = settings.DOUBAO_SEED_BASE_URL
        self.model = settings.DOUBAO_SEED_MODEL
        self.timeout = settings.DOUBAO_SEED_TIMEOUT_SECONDS

    def is_available(self) -> bool:
        return bool(self.base_url and self.model and (self.api_key or (self.app_key and self.access_key)))

    async def generate_spec(self, *, format_: str, request_spec: dict[str, Any], source_items: list[dict[str, Any]]) -> dict[str, Any]:
        if settings.MOCK_AI or not self.is_available():
            return fallback_office_spec(format_, request_spec, source_items)

        fmt = _clean_format(format_)
        sources = []
        for idx, item in enumerate(source_items[:12], 1):
            sources.append({
                "ref": f"S{idx}",
                "title": item.get("title"),
                "summary": item.get("summary"),
                "key_points": item.get("key_points") or [],
                "tasks": item.get("tasks") or [],
                "raw_text": _text(item.get("raw_text"), 1200),
            })
        system = (
            "你是会意 Agent 的 Office 结构规划器。你只负责内容结构，不负责生成二进制文件。"
            "必须严格输出 JSON 对象，不要 Markdown 解释，不要代码块。"
            "只依据用户需求、补充资料和 sources 生成；不得编造作者、会议结论、数字、引用、页码或经历。"
            "本地代码会用 python-pptx/python-docx/openpyxl 渲染真实文件。"
        )
        schema_hint = {
            "pptx": "JSON 字段：format, topic, natural_language, outline, page_count, palette, template_name, font, layouts, slides, chart_type, chart_data, flow_steps, references。slides 项含 layout/title/bullets/speaker_notes/chart_type/chart_data/flow_steps。",
            "docx": "JSON 字段：format, topic, natural_language, outline, page_count, palette, template_name, font, sections, table, references。sections 项含 heading/paragraphs/bullets。",
            "xlsx": "JSON 字段：format, topic, natural_language, outline, page_count, palette, template_name, font, sheets, chart_type, references。sheets 项含 name/rows，rows 是二维数组。",
        }[fmt]
        user = json.dumps({
            "target_format": fmt,
            "schema": schema_hint,
            "request": request_spec,
            "sources": sources,
            "rules": [
                "中文输出。",
                "PPT 每页 3-5 条 bullet，给出 title/catalog/body/chart/flow/summary 等 layout。",
                "Word 使用多级章节、正文段落、列表、表格、引用来源。",
                "Excel 使用多 sheet、表头、可计算数据行，并给出适合图表的数据。",
                "资料不足时显式写入仍需补充，不要杜撰。",
            ],
        }, ensure_ascii=False)
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": 4500,
        }
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.app_key and self.access_key:
            headers["X-Api-App-Key"] = self.app_key
            headers["X-Api-Access-Key"] = self.access_key
            headers["X-Api-Resource-Id"] = self.resource_id
            headers["X-Api-Request-Id"] = str(uuid.uuid4())
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                resp = await client.post(f"{self.base_url}/chat/completions", headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data.get("choices", [{}])[0].get("message", {}).get("content") or "{}"
            return sanitize_office_spec(_parse_jsonish(content), fmt, request_spec, source_items)
        except Exception as e:
            logger.warning("doubao_seed_office_failed err=%s", e)
            raise OfficeAgentError(f"豆包 Seed 生成 Office 结构失败：{e}")


async def generate_agent_office_spec(format_: str, request_spec: dict[str, Any], source_items: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    fmt = _clean_format(format_)
    if office_seed.is_available() and not settings.MOCK_AI:
        try:
            return await office_seed.generate_spec(format_=fmt, request_spec=request_spec, source_items=source_items), "doubao_seed"
        except OfficeAgentError:
            logger.info("office_agent_fallback_to_local format=%s", fmt)
    return fallback_office_spec(fmt, request_spec, source_items), "local_template"


office_seed = OfficeSeedProvider()
