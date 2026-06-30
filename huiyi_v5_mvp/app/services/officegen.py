"""Office file generation helpers.

LLMs may draft structure; this module owns OOXML assembly and conservative
styling so files stay compatible with WPS and Microsoft Office.
"""
from __future__ import annotations

import base64
import io
from typing import Any


class OfficeGenError(Exception):
    pass


MEDIA_TYPES = {
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


PALETTES = {
    "teal": {"accent": "16807A", "dark": "1D2634", "muted": "5A6A80", "soft": "EFF6F5"},
    "blue": {"accent": "2563A8", "dark": "172235", "muted": "5B6B83", "soft": "EDF4FB"},
    "green": {"accent": "3F8F5B", "dark": "1D2E26", "muted": "607065", "soft": "F0F7F2"},
    "slate": {"accent": "52616F", "dark": "1F2933", "muted": "6B7280", "soft": "F3F5F7"},
}


def _palette(spec: dict[str, Any]) -> dict[str, str]:
    raw = str(spec.get("palette") or "teal").strip().lower()
    if raw in PALETTES:
        return PALETTES[raw]
    if raw.startswith("#") and len(raw) == 7:
        return {"accent": raw[1:].upper(), "dark": "1D2634", "muted": "5A6A80", "soft": "F6F8FA"}
    return PALETTES["teal"]


def _topic(spec: dict[str, Any]) -> str:
    return str(spec.get("topic") or spec.get("title") or "会意 Office 文档").strip()[:120] or "会意 Office 文档"


def _font(spec: dict[str, Any]) -> str:
    return str(spec.get("font") or "Arial").strip()[:40] or "Arial"


def _text(value: Any, limit: int = 800) -> str:
    return str(value or "").replace("\x00", " ").strip()[:limit]


def _items(value: Any, limit: int = 12, item_limit: int = 240) -> list[str]:
    if isinstance(value, str):
        value = [x.strip() for x in value.replace("\r", "\n").split("\n") if x.strip()]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, dict):
            text = item.get("title") or item.get("heading") or item.get("content") or item.get("text")
        else:
            text = item
        text = _text(text, item_limit)
        if text:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _outline(spec: dict[str, Any], limit: int = 10) -> list[str]:
    outline = _items(spec.get("outline"), limit=limit)
    if outline:
        return outline
    natural = _items(spec.get("natural_language"), limit=limit)
    if natural:
        return natural
    return ["背景与目标", "核心内容", "数据与证据", "行动计划", "总结"]


def _rgb_tuple(hex_color: str) -> tuple[int, int, int]:
    raw = (hex_color or "000000").strip().lstrip("#")[:6]
    if len(raw) != 6:
        raw = "000000"
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return 0, 0, 0


def _ppt_rgb(hex_color: str):
    from pptx.dml.color import RGBColor

    return RGBColor(*_rgb_tuple(hex_color))


def _docx_rgb(hex_color: str):
    from docx.shared import RGBColor

    return RGBColor(*_rgb_tuple(hex_color))


def _chart_rows(spec: dict[str, Any]) -> list[tuple[str, float]]:
    rows = spec.get("chart_data") or spec.get("data")
    if not isinstance(rows, list) or not rows:
        return [("Q1", 28), ("Q2", 42), ("Q3", 35), ("Q4", 51)]
    out: list[tuple[str, float]] = []
    for row in rows[:12]:
        if isinstance(row, dict):
            label = _text(row.get("label") or row.get("name") or row.get("category"), 40)
            value = row.get("value") or row.get("amount") or row.get("count") or 0
        elif isinstance(row, (list, tuple)) and len(row) >= 2:
            label, value = _text(row[0], 40), row[1]
        else:
            continue
        try:
            out.append((label or f"项 {len(out) + 1}", float(value)))
        except (TypeError, ValueError):
            continue
    return out or [("A", 1), ("B", 2), ("C", 3)]


def _image_blobs(spec: dict[str, Any], limit: int = 4) -> list[io.BytesIO]:
    raw_images = spec.get("images")
    if isinstance(spec.get("image_base64"), str):
        raw_images = [spec.get("image_base64")]
    if not isinstance(raw_images, list):
        return []
    blobs: list[io.BytesIO] = []
    for item in raw_images[:limit]:
        data = item.get("data") or item.get("base64") if isinstance(item, dict) else item
        if not isinstance(data, str):
            continue
        if "," in data and data.lower().startswith("data:image/"):
            data = data.split(",", 1)[1]
        try:
            payload = base64.b64decode(data, validate=True)
        except Exception:
            continue
        if 0 < len(payload) <= 8 * 1024 * 1024:
            blobs.append(io.BytesIO(payload))
    return blobs


def build_pptx(spec: dict[str, Any], template_bytes: bytes | None = None) -> bytes:
    try:
        from pptx import Presentation
        from pptx.chart.data import CategoryChartData
        from pptx.enum.chart import XL_CHART_TYPE
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.enum.text import PP_ALIGN
        from pptx.util import Inches, Pt
    except ImportError as e:
        raise OfficeGenError(f"python-pptx 未安装：{e}")

    try:
        prs = Presentation(io.BytesIO(template_bytes)) if template_bytes else Presentation()
    except Exception as e:
        raise OfficeGenError(f"PPT 模板无法读取：{e}")
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    palette = _palette(spec)
    font = _font(spec)
    topic = _topic(spec)
    outline = _outline(spec, limit=20)
    images = _image_blobs(spec)
    layouts = _items(spec.get("layouts"), limit=20, item_limit=40) or ["title", "catalog", "body", "chart", "summary"]
    page_count = max(1, min(60, int(spec.get("page_count") or spec.get("slide_count") or len(layouts) or 5)))
    accent = _ppt_rgb(palette["accent"])
    dark = _ppt_rgb(palette["dark"])
    muted = _ppt_rgb(palette["muted"])
    soft = _ppt_rgb(palette["soft"])

    def add_run(paragraph, text: str, size=18, bold=False, color=None):
        run = paragraph.add_run()
        run.text = _text(text, 900)
        run.font.name = font
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = color or dark
        return run

    def slide_chrome(slide, marker: str = ""):
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), prs.slide_width, Inches(0.08))
        bar.fill.solid()
        bar.fill.fore_color.rgb = accent
        bar.line.fill.background()
        if marker:
            tag = slide.shapes.add_textbox(Inches(11.1), Inches(0.34), Inches(1.45), Inches(0.28))
            tf = tag.text_frame
            tf.clear()
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.RIGHT
            add_run(p, marker, 9, True, accent)

    def title(slide, text: str, sub: str = ""):
        slide_chrome(slide, sub)
        box = slide.shapes.add_textbox(Inches(0.72), Inches(0.48), Inches(11.9), Inches(0.76))
        tf = box.text_frame
        tf.clear()
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.LEFT
        add_run(p, text, 28, True, dark)
        if sub:
            sb = slide.shapes.add_textbox(Inches(0.74), Inches(1.17), Inches(11.5), Inches(0.36))
            stf = sb.text_frame
            stf.clear()
            add_run(stf.paragraphs[0], sub, 11, False, muted)

    def bullet_block(slide, bullets: list[str], x=0.85, y=1.62, w=7.5, h=4.8):
        body = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = body.text_frame
        tf.clear()
        tf.word_wrap = True
        for i, bullet in enumerate(bullets[:7]):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.space_after = Pt(7)
            p.level = 0
            add_run(p, bullet, 17 if i == 0 else 15, i == 0, dark)

    def add_cover():
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        slide.background.fill.solid()
        slide.background.fill.fore_color.rgb = soft
        accent_panel = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(0.24), Inches(7.5))
        accent_panel.fill.solid()
        accent_panel.fill.fore_color.rgb = accent
        accent_panel.line.fill.background()
        title(slide, topic, _text(spec.get("subtitle") or spec.get("template_name") or "会意 Agent 生成", 120))
        for i, item in enumerate(outline[:3]):
            chip = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(0.78 + i * 3.35), Inches(5.62), Inches(2.9), Inches(0.58))
            chip.fill.solid()
            chip.fill.fore_color.rgb = _ppt_rgb("FFFFFF")
            chip.line.color.rgb = accent
            chip.text_frame.clear()
            add_run(chip.text_frame.paragraphs[0], item, 11, True, dark)
        tag = slide.shapes.add_textbox(Inches(0.78), Inches(6.52), Inches(5.8), Inches(0.36))
        add_run(tag.text_frame.paragraphs[0], "PPTX · WPS / Microsoft Office compatible", 11, False, accent)

    def add_catalog():
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        title(slide, "目录", "Agenda")
        bullet_block(slide, [f"{i + 1}. {x}" for i, x in enumerate(outline[:8])], w=9.8)

    def add_body(idx: int, heading: str, slide_spec: dict[str, Any] | None = None):
        slide_spec = slide_spec or {}
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        title(slide, heading, f"{idx:02d}")
        bullets = _items(slide_spec.get("bullets"), limit=7) or _items(spec.get("bullets"), limit=6) or [
            f"围绕“{heading}”展开核心事实与结论",
            "保留可复核的来源线索，避免过度填充",
            "导出后可继续在 Office/WPS 中二次编辑",
        ]
        bullet_block(slide, bullets)
        if images:
            try:
                img = images[(idx - 1) % len(images)]
                img.seek(0)
                slide.shapes.add_picture(img, Inches(9.05), Inches(1.78), width=Inches(3.15))
                return
            except Exception:
                pass
        side = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(9.05), Inches(1.78), Inches(3.15), Inches(3.8))
        side.fill.solid()
        side.fill.fore_color.rgb = soft
        side.line.color.rgb = accent
        stf = side.text_frame
        stf.clear()
        add_run(stf.paragraphs[0], "备注", 14, True, accent)
        p = stf.add_paragraph()
        add_run(p, _text(slide_spec.get("speaker_notes") or slide_spec.get("notes") or spec.get("notes") or "支持文本框、图片位、图表页与流程页的组合生成。", 180), 12, False, muted)

    def add_chart(layout_name: str = "chart", slide_spec: dict[str, Any] | None = None):
        slide_spec = slide_spec or {}
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        title(slide, _text(slide_spec.get("title") or "图表分析", 100), "Chart")
        chart_data = CategoryChartData()
        rows = _chart_rows(slide_spec if slide_spec.get("chart_data") else spec)
        chart_data.categories = [r[0] for r in rows]
        chart_data.add_series("数值", [r[1] for r in rows])
        chart_type = str(slide_spec.get("chart_type") or spec.get("chart_type") or ("pie" if layout_name == "pie" else "bar")).lower()
        xl_type = XL_CHART_TYPE.PIE if chart_type == "pie" else (XL_CHART_TYPE.LINE if chart_type == "line" else XL_CHART_TYPE.COLUMN_CLUSTERED)
        chart = slide.shapes.add_chart(xl_type, Inches(0.9), Inches(1.65), Inches(7.6), Inches(4.55), chart_data).chart
        chart.has_legend = chart_type == "pie"
        bullets = _items(slide_spec.get("bullets"), limit=4) or ["支持柱状图、折线图、饼图嵌入。", "图表数据可由 Agent 结构化传入。", "保持标准 PPTX 图表对象，便于二次编辑。"]
        bullet_block(slide, bullets, 9.1, 1.72, 3.1, 3.8)

    def add_flow(slide_spec: dict[str, Any] | None = None):
        slide_spec = slide_spec or {}
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        title(slide, _text(slide_spec.get("title") or "流程图", 100), "SmartArt-compatible static flow")
        steps = _items(slide_spec.get("flow_steps"), limit=5, item_limit=80) or _items(spec.get("flow_steps"), limit=5, item_limit=80) or outline[:5]
        step_w = 2.0
        y = 2.8
        for i, step in enumerate(steps[:5]):
            x = 0.85 + i * 2.45
            shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(step_w), Inches(0.86))
            shape.fill.solid()
            shape.fill.fore_color.rgb = soft if i % 2 else accent
            shape.line.color.rgb = accent
            shape.text_frame.clear()
            add_run(shape.text_frame.paragraphs[0], step, 12, True, dark if i % 2 else _ppt_rgb("FFFFFF"))
            if i < len(steps[:5]) - 1:
                arrow = slide.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(x + step_w + 0.12), Inches(y + 0.2), Inches(0.55), Inches(0.32))
                arrow.fill.solid()
                arrow.fill.fore_color.rgb = accent
                arrow.line.color.rgb = accent

    def add_summary():
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        title(slide, "总结与下一步", "Summary")
        bullets = _items(spec.get("summary_points"), limit=5) or [
            "结论已经按 Office 原生对象封装",
            "复杂样式采用保守排版，优先保证跨版本打开稳定",
            "后续可在对话中补充资料并再次生成",
        ]
        bullet_block(slide, bullets, w=9.7)

    slides = spec.get("slides") if isinstance(spec.get("slides"), list) else []
    if slides:
        for i, slide_spec in enumerate(slides[:page_count]):
            if not isinstance(slide_spec, dict):
                continue
            name = str(slide_spec.get("layout") or "body").lower()
            heading = _text(slide_spec.get("title") or outline[i % len(outline)], 100)
            if name in {"title", "cover", "封面", "标题页"}:
                add_cover()
            elif name in {"catalog", "agenda", "toc", "目录", "目录页"}:
                add_catalog()
            elif name in {"chart", "bar", "line", "pie", "图表", "图表页"}:
                add_chart(name, slide_spec)
            elif name in {"flow", "smartart", "process", "流程", "流程图"}:
                add_flow(slide_spec)
            elif name in {"summary", "总结", "总结页"}:
                add_summary()
            else:
                add_body(len(prs.slides), heading, slide_spec)

    remaining_layouts = max(0, page_count - len(prs.slides))
    for raw in layouts[:remaining_layouts]:
        name = str(raw).lower()
        if name in {"title", "cover", "封面", "标题页"}:
            add_cover()
        elif name in {"catalog", "agenda", "toc", "目录", "目录页"}:
            add_catalog()
        elif name in {"chart", "bar", "line", "pie", "图表", "图表页"}:
            add_chart(name)
        elif name in {"flow", "smartart", "process", "流程", "流程图"}:
            add_flow()
        elif name in {"summary", "总结", "总结页"}:
            add_summary()
        else:
            idx = len(prs.slides)
            add_body(idx, raw or f"正文页 {idx}")
    while len(prs.slides) < page_count:
        add_body(len(prs.slides), outline[(len(prs.slides) - 1) % len(outline)])

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _add_field(paragraph, instruction: str):
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = instruction
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend([begin, instr, separate, end])


def build_docx(spec: dict[str, Any], template_bytes: bytes | None = None) -> bytes:
    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.shared import Inches, Pt
    except ImportError as e:
        raise OfficeGenError(f"python-docx 未安装：{e}")

    try:
        doc = Document(io.BytesIO(template_bytes)) if template_bytes else Document()
    except Exception as e:
        raise OfficeGenError(f"Word 模板无法读取：{e}")
    topic = _topic(spec)
    outline = _outline(spec, limit=18)
    palette = _palette(spec)
    font = _font(spec)
    images = _image_blobs(spec)
    doc.core_properties.title = topic

    normal = doc.styles["Normal"]
    normal.font.name = font
    normal.font.size = Pt(10.5)
    for style_name in ["Heading 1", "Heading 2", "Heading 3"]:
        style = doc.styles[style_name]
        style.font.name = font
        style.font.color.rgb = _docx_rgb(palette["dark"])

    section = doc.sections[0]
    section.top_margin = Inches(0.8)
    section.bottom_margin = Inches(0.75)
    header = section.header.paragraphs[0]
    header.text = _text(spec.get("header") or "会意 Agent 生成文档", 80)
    header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run("第 ")
    _add_field(footer, "PAGE")
    footer.add_run(" 页")

    title = doc.add_heading(topic, 0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if spec.get("watermark"):
        mark = doc.add_paragraph(_text(spec.get("watermark"), 80))
        mark.alignment = WD_ALIGN_PARAGRAPH.CENTER
        mark.runs[0].font.color.rgb = _docx_rgb("B7BEC8")
        mark.runs[0].font.size = Pt(18)
    doc.add_paragraph(_text(spec.get("natural_language") or spec.get("abstract") or "本文档由会意 Agent 根据输入主题、大纲与资料生成，可继续在 Word/WPS 中编辑。", 600))
    for img in images[:2]:
        try:
            img.seek(0)
            doc.add_picture(img, width=Inches(5.6))
        except Exception:
            continue

    doc.add_heading("目录", level=1)
    p = doc.add_paragraph()
    _add_field(p, r'TOC \o "1-3" \h \z \u')

    sections = spec.get("sections") if isinstance(spec.get("sections"), list) else []
    if not sections:
        sections = [{"heading": h, "paragraphs": []} for h in outline]
    for i, sec in enumerate(sections[:24], 1):
        heading = _text(sec.get("heading") or sec.get("title") or outline[(i - 1) % len(outline)], 100) if isinstance(sec, dict) else _text(sec, 100)
        doc.add_heading(f"{i}. {heading}", level=1)
        paragraphs = sec.get("paragraphs") if isinstance(sec, dict) else None
        paras = _items(paragraphs, limit=6, item_limit=700) or [
            f"本节围绕“{heading}”展开说明。",
            "正文采用统一段落格式，保留后续二次编辑空间。",
        ]
        for para in paras:
            doc.add_paragraph(para)
        bullets = _items(sec.get("bullets") if isinstance(sec, dict) else None, limit=6)
        for bullet in bullets:
            doc.add_paragraph(bullet, style="List Bullet")

    table_rows = spec.get("table") or spec.get("tables")
    if isinstance(table_rows, list) and table_rows:
        first = table_rows[0]
        rows = first if first and isinstance(first[0], (list, tuple)) else table_rows
    else:
        rows = [["项目", "说明", "状态"], ["兼容性", "标准 DOCX", "完成"], ["后续编辑", "支持 Word/WPS 修改", "可用"]]
    rows = rows[:20]
    if rows and isinstance(rows[0], (list, tuple)):
        doc.add_heading("附表", level=1)
        table = doc.add_table(rows=1, cols=len(rows[0]))
        table.style = "Table Grid"
        for j, cell in enumerate(rows[0]):
            table.rows[0].cells[j].text = _text(cell, 80)
        for row in rows[1:]:
            cells = table.add_row().cells
            for j, cell in enumerate(list(row)[: len(cells)]):
                cells[j].text = _text(cell, 180)

    references = _items(spec.get("references") or spec.get("citations"), limit=12, item_limit=240)
    if references:
        doc.add_heading("引用与资料来源", level=1)
        for ref in references:
            doc.add_paragraph(ref, style="List Number")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def build_xlsx(spec: dict[str, Any], template_bytes: bytes | None = None) -> bytes:
    try:
        from openpyxl import Workbook, load_workbook
        from openpyxl.chart import BarChart, LineChart, PieChart, RadarChart, Reference, ScatterChart, Series
        from openpyxl.formatting.rule import ColorScaleRule
        from openpyxl.styles import Alignment, Font, PatternFill, Border, Side
        from openpyxl.worksheet.datavalidation import DataValidation
    except ImportError as e:
        raise OfficeGenError(f"openpyxl 未安装：{e}")

    try:
        wb = load_workbook(io.BytesIO(template_bytes)) if template_bytes else Workbook()
    except Exception as e:
        raise OfficeGenError(f"Excel 模板无法读取：{e}")
    palette = _palette(spec)
    topic = _topic(spec)
    outline = _outline(spec, limit=12)
    accent = palette["accent"]
    dark = palette["dark"]
    soft = palette["soft"]
    header_fill = PatternFill("solid", fgColor=accent)
    soft_fill = PatternFill("solid", fgColor=soft)
    thin = Side(style="thin", color="D8DEE8")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    sheets = spec.get("sheets") if isinstance(spec.get("sheets"), list) else []
    if not sheets:
        sheets = [
            {"name": "总览", "rows": [["类别", "数值", "状态"], *[[x, (i + 1) * 12, "进行中"] for i, x in enumerate(outline[:8])]]},
            {"name": "数据", "rows": [["项目", "Q1", "Q2", "Q3"], ["样例A", 12, 18, 22], ["样例B", 9, 16, 27], ["样例C", 15, 20, 31]]},
        ]

    while len(wb.worksheets) > 1 and not template_bytes:
        wb.remove(wb.worksheets[-1])
    if not template_bytes:
        wb.active.title = _text(sheets[0].get("name") or "总览", 31)

    for index, sheet_spec in enumerate(sheets[:12]):
        name = _text(sheet_spec.get("name") or f"Sheet{index + 1}", 31).replace("/", "-") or f"Sheet{index + 1}"
        ws = wb.worksheets[index] if index < len(wb.worksheets) else wb.create_sheet(name)
        ws.title = name[:31]
        rows = sheet_spec.get("rows") if isinstance(sheet_spec.get("rows"), list) else []
        if not rows:
            rows = [["项目", "数值", "状态"], *[[x, (i + 1) * 10, "待确认"] for i, x in enumerate(outline[:8])]]
        for r_idx, row in enumerate(rows[:200], 1):
            for c_idx, value in enumerate(list(row)[:30], 1):
                cell = ws.cell(r_idx, c_idx, value)
                cell.border = border
                cell.alignment = Alignment(vertical="center", wrap_text=True)
                if r_idx == 1:
                    cell.fill = header_fill
                    cell.font = Font(color="FFFFFF", bold=True)
                elif r_idx % 2 == 0:
                    cell.fill = soft_fill
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for col in range(1, min(8, ws.max_column) + 1):
            ws.column_dimensions[chr(64 + col)].width = 16 if col == 1 else 13

        if ws.max_row >= 3 and ws.max_column >= 2:
            ws.cell(ws.max_row + 2, 1, "合计")
            ws.cell(ws.max_row, 1).font = Font(bold=True, color=dark)
            ws.cell(ws.max_row, 2, f"=SUM(B2:B{ws.max_row - 2})")
            ws.conditional_formatting.add(f"B2:B{max(2, ws.max_row - 2)}", ColorScaleRule(start_type="min", start_color="F7FBFF", end_type="max", end_color=accent))
            dv = DataValidation(type="list", formula1='"待确认,进行中,完成"', allow_blank=True)
            ws.add_data_validation(dv)
            dv.add(f"C2:C{max(2, ws.max_row - 2)}")

        merge = sheet_spec.get("merge")
        if isinstance(merge, str):
            try:
                ws.merge_cells(merge)
            except Exception:
                pass

    summary = wb.worksheets[0]
    if "汇总" not in wb.sheetnames:
        ws = wb.create_sheet("汇总")
    else:
        ws = wb["汇总"]
    ws["A1"] = topic
    ws["A1"].font = Font(size=16, bold=True, color=dark)
    ws["A3"] = "说明"
    ws["B3"] = _text(spec.get("natural_language") or "支持多 Sheet、公式、数据校验、条件格式和图表嵌入。", 500)
    ws["A5"] = "VLOOKUP 示例"
    ws["B5"] = f'=VLOOKUP(A2,\'{summary.title}\'!A:C,2,FALSE)'
    ws["A6"] = "数据透视基础"
    ws["B6"] = "已生成汇总工作表；真实透视缓存需由 Excel/WPS 打开后刷新。"
    for cell in ["A3", "A5", "A6"]:
        ws[cell].font = Font(bold=True, color=dark)
    ws.column_dimensions["A"].width = 18
    ws.column_dimensions["B"].width = 52
    ws["B3"].alignment = Alignment(wrap_text=True)

    chart_source = summary
    if chart_source.max_row >= 3 and chart_source.max_column >= 2:
        data = Reference(chart_source, min_col=2, min_row=1, max_row=min(chart_source.max_row, 8))
        cats = Reference(chart_source, min_col=1, min_row=2, max_row=min(chart_source.max_row, 8))
        bar = BarChart()
        bar.title = "柱状图"
        bar.add_data(data, titles_from_data=True)
        bar.set_categories(cats)
        summary.add_chart(bar, "E2")

        line = LineChart()
        line.title = "折线图"
        line.add_data(data, titles_from_data=True)
        line.set_categories(cats)
        summary.add_chart(line, "E18")

        pie = PieChart()
        pie.title = "饼图"
        pie.add_data(data, titles_from_data=True)
        pie.set_categories(cats)
        summary.add_chart(pie, "M2")

        try:
            radar = RadarChart()
            radar.title = "雷达图"
            radar.add_data(data, titles_from_data=True)
            radar.set_categories(cats)
            summary.add_chart(radar, "M18")
        except Exception:
            pass

        if chart_source.max_column >= 3:
            scatter = ScatterChart()
            scatter.title = "散点图"
            xvalues = Reference(chart_source, min_col=2, min_row=2, max_row=min(chart_source.max_row, 8))
            yvalues = Reference(chart_source, min_col=3, min_row=2, max_row=min(chart_source.max_row, 8))
            scatter.series.append(Series(yvalues, xvalues, title="散点"))
            summary.add_chart(scatter, "E34")

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build_office_file(format_: str, spec: dict[str, Any], template_bytes: bytes | None = None) -> tuple[bytes, str, str]:
    fmt = str(format_ or spec.get("format") or "").strip().lower()
    if fmt not in MEDIA_TYPES:
        raise OfficeGenError("format 必须是 pptx/docx/xlsx")
    if fmt == "pptx":
        payload = build_pptx(spec, template_bytes)
    elif fmt == "docx":
        payload = build_docx(spec, template_bytes)
    else:
        payload = build_xlsx(spec, template_bytes)
    return payload, MEDIA_TYPES[fmt], fmt
