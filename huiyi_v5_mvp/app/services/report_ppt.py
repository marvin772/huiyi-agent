"""Knowledge-grounded PPT report generation.

The model only drafts structured slide content. Local code owns file assembly,
layout and styling.
"""
from __future__ import annotations

import io
import json
import logging
import uuid
from typing import Any, Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class ReportPptError(Exception):
    pass


def _strlist(value: Any, limit: int = 8, item_limit: int = 220) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = str(item or "").strip()
        if text:
            out.append(text[:item_limit])
        if len(out) >= limit:
            break
    return out


def _clean_slide(raw: Any, fallback_title: str) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    title = str(raw.get("title") or fallback_title).strip()[:80] or fallback_title
    bullets = _strlist(raw.get("bullets"), limit=6, item_limit=180)
    notes = str(raw.get("speaker_notes") or raw.get("notes") or "").strip()[:600]
    refs = _strlist(raw.get("evidence_refs"), limit=4, item_limit=80)
    return {
        "title": title,
        "bullets": bullets or ["资料不足，需补充来源。"],
        "speaker_notes": notes,
        "evidence_refs": refs,
    }


def sanitize_deck(raw: Any, topic: str, source_items: list[dict[str, Any]], slide_count: int) -> dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    title = str(raw.get("title") or topic or "会意汇报").strip()[:90] or "会意汇报"
    subtitle = str(raw.get("subtitle") or "基于会意知识库生成").strip()[:120]
    slides_in = raw.get("slides") if isinstance(raw.get("slides"), list) else []
    slides = [_clean_slide(s, f"第 {i + 1} 页") for i, s in enumerate(slides_in[:slide_count])]
    if not slides:
        slides = fallback_deck(topic, source_items, slide_count)["slides"]
    return {"title": title, "subtitle": subtitle, "slides": slides[:slide_count]}


def fallback_deck(topic: str, source_items: list[dict[str, Any]], slide_count: int = 8) -> dict[str, Any]:
    title = (topic or "会意汇报").strip() or "会意汇报"
    slides: list[dict[str, Any]] = [
        {
            "title": "汇报目标",
            "bullets": [
                "梳理已归档材料里的核心事实",
                "提炼可直接汇报的结论、证据与行动项",
                "标出仍需补充的来源或待确认内容",
            ],
            "speaker_notes": "",
            "evidence_refs": [],
        }
    ]
    for item in source_items[: max(1, slide_count - 2)]:
        bullets = []
        if item.get("summary"):
            bullets.append(str(item["summary"])[:180])
        bullets.extend(_strlist(item.get("key_points"), limit=4, item_limit=160))
        if not bullets:
            bullets.append("该来源已有归档，但摘要信息较少。")
        slides.append({
            "title": str(item.get("title") or "来源材料")[:80],
            "bullets": bullets[:5],
            "speaker_notes": "",
            "evidence_refs": [str(item.get("title") or "")[:80]],
        })
    slides.append({
        "title": "下一步",
        "bullets": [
            "补齐缺失证据与引用来源",
            "根据听众删减细节并增加过渡页",
            "导出后人工检查术语、数字和事实边界",
        ],
        "speaker_notes": "",
        "evidence_refs": [],
    })
    return {"title": title, "subtitle": "基于会意知识库生成", "slides": slides[:slide_count]}


class DoubaoSeedProvider:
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

    async def generate_deck(
        self,
        *,
        topic: str,
        purpose: str,
        audience: str,
        scenario: str,
        source_items: list[dict[str, Any]],
        extra_notes: str = "",
        slide_count: int = 8,
    ) -> dict[str, Any]:
        if settings.MOCK_AI or not self.is_available():
            return fallback_deck(topic, source_items, slide_count)

        sources = []
        for idx, item in enumerate(source_items[:12], 1):
            sources.append({
                "ref": f"S{idx}",
                "title": item.get("title"),
                "summary": item.get("summary"),
                "key_points": item.get("key_points") or [],
                "tasks": item.get("tasks") or [],
            })
        system = (
            "你是会意 Agent 的汇报内容规划器。只依据用户提供的知识库来源和补充资料生成 PPT 大纲，"
            "不要编造作者、期刊、年份、数字、会议结论或未出现的事实。"
            "严格输出 JSON：{title, subtitle, slides:[{title, bullets, speaker_notes, evidence_refs}]}。"
            "bullets 每页 3-5 条，evidence_refs 使用来源 ref，如 S1/S2。中文输出。"
        )
        user = json.dumps({
            "topic": topic,
            "purpose": purpose,
            "audience": audience,
            "scenario": scenario,
            "slide_count": slide_count,
            "extra_notes": (extra_notes or "")[:4000],
            "sources": sources,
        }, ensure_ascii=False)
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.25,
            "max_tokens": 3500,
        }
        headers = {
            "Content-Type": "application/json",
        }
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
            return sanitize_deck(json.loads(content), topic, source_items, slide_count)
        except Exception as e:
            logger.warning("doubao_seed_report_failed err=%s", e)
            raise ReportPptError(f"豆包 Seed 生成失败：{e}")


def build_pptx(deck: dict[str, Any], source_items: list[dict[str, Any]]) -> bytes:
    try:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.enum.text import PP_ALIGN
        from pptx.util import Inches, Pt
    except ImportError:
        raise ReportPptError("python-pptx 未安装")

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    ink = RGBColor(29, 38, 52)
    muted = RGBColor(90, 106, 128)
    accent = RGBColor(22, 128, 122)
    pale = RGBColor(239, 246, 245)

    def set_run(run, size=22, bold=False, color=ink):
        run.font.name = "Arial"
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color

    def add_title(slide, title, subtitle=""):
        box = slide.shapes.add_textbox(Inches(0.72), Inches(0.5), Inches(11.9), Inches(0.72))
        tf = box.text_frame
        tf.clear()
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.LEFT
        run = p.add_run()
        run.text = title
        set_run(run, 28, True, ink)
        if subtitle:
            sub = slide.shapes.add_textbox(Inches(0.74), Inches(1.18), Inches(11.4), Inches(0.34))
            stf = sub.text_frame
            stf.clear()
            sr = stf.paragraphs[0].add_run()
            sr.text = subtitle
            set_run(sr, 11, False, muted)

    cover = prs.slides.add_slide(prs.slide_layouts[6])
    cover.background.fill.solid()
    cover.background.fill.fore_color.rgb = pale
    add_title(cover, str(deck.get("title") or "会意汇报"), str(deck.get("subtitle") or ""))
    tag = cover.shapes.add_textbox(Inches(0.78), Inches(6.58), Inches(5.8), Inches(0.32))
    tr = tag.text_frame.paragraphs[0].add_run()
    tr.text = "Huiyi Agent · knowledge-grounded deck"
    set_run(tr, 11, False, accent)

    for idx, slide_data in enumerate(deck.get("slides") or [], 1):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        add_title(slide, str(slide_data.get("title") or f"第 {idx} 页"), f"{idx:02d}")
        body = slide.shapes.add_textbox(Inches(0.86), Inches(1.65), Inches(7.4), Inches(4.7))
        tf = body.text_frame
        tf.clear()
        tf.word_wrap = True
        for i, bullet in enumerate(slide_data.get("bullets") or []):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.level = 0
            p.space_after = Pt(8)
            r = p.add_run()
            r.text = str(bullet)
            set_run(r, 18 if i == 0 else 16, i == 0, ink)
        refs = slide_data.get("evidence_refs") or []
        side = slide.shapes.add_textbox(Inches(9.0), Inches(1.72), Inches(3.25), Inches(3.9))
        stf = side.text_frame
        stf.clear()
        head = stf.paragraphs[0].add_run()
        head.text = "证据来源"
        set_run(head, 13, True, accent)
        if refs:
            for ref in refs[:5]:
                p = stf.add_paragraph()
                p.space_after = Pt(4)
                r = p.add_run()
                r.text = str(ref)
                set_run(r, 11, False, muted)
        else:
            p = stf.add_paragraph()
            r = p.add_run()
            r.text = "基于已归档资料汇总"
            set_run(r, 11, False, muted)
        if slide_data.get("speaker_notes"):
            notes = slide.notes_slide.notes_text_frame
            notes.text = str(slide_data.get("speaker_notes") or "")

    if source_items:
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        add_title(slide, "来源清单", "归档记录 / 知识库条目")
        body = slide.shapes.add_textbox(Inches(0.86), Inches(1.58), Inches(11.6), Inches(5.1))
        tf = body.text_frame
        tf.clear()
        for i, item in enumerate(source_items[:10]):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.space_after = Pt(5)
            r = p.add_run()
            r.text = f"S{i + 1}  {item.get('title') or '未命名来源'}"
            set_run(r, 13, False, ink)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


doubao_seed = DoubaoSeedProvider()
