"""课件/资料文字抽取：PDF / PPT/PPTX / DOC/DOCX / TXT/MD。"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import tempfile

MAX_CHARS = 20000  # 抽取上限，避免超长课件撑爆 LLM 上下文


def extract_text(filename: str, data: bytes) -> str:
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        text = _from_pdf(data)
    elif name.endswith(".ppt"):
        text = _from_pptx(_convert_office(data, ".ppt", "pptx"))
    elif name.endswith(".pptx"):
        text = _from_pptx(data)
    elif name.endswith(".doc"):
        text = _from_doc(data)
    elif name.endswith(".docx"):
        text = _from_docx(data)
    elif name.endswith((".txt", ".md", ".csv")):
        text = data.decode("utf-8", errors="ignore")
    elif name.endswith(".xlsx"):
        text = _from_excel(data)
    elif name.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
        text = _from_image(data, filename)
    else:
        raise ValueError("仅支持 PDF / PPT/PPTX / Word(DOC/DOCX) / Excel / CSV / TXT / 图片")
    text = (text or "").strip()
    if not text:
        raise ValueError("没有从文件里抽到文字（可能是扫描件/纯图片，需 OCR）")
    return text[:MAX_CHARS]


def _from_pdf(data: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _from_pptx(data: bytes) -> str:
    from pptx import Presentation
    prs = Presentation(io.BytesIO(data))
    lines = []
    for i, slide in enumerate(prs.slides, 1):
        lines.append(f"【第 {i} 页】")
        for shape in slide.shapes:
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    t = "".join(run.text for run in para.runs).strip()
                    if t:
                        lines.append(t)
    return "\n".join(lines)


def _from_docx(data: bytes) -> str:
    from docx import Document
    doc = Document(io.BytesIO(data))
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())


def _from_doc(data: bytes) -> str:
    try:
        return _from_docx(_convert_office(data, ".doc", "docx"))
    except ValueError:
        converter = shutil.which("textutil")
        if not converter:
            raise
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "input.doc")
            with open(path, "wb") as f:
                f.write(data)
            proc = subprocess.run(
                [converter, "-convert", "txt", "-stdout", path],
                check=False,
                capture_output=True,
            )
            if proc.returncode != 0:
                detail = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
                raise ValueError(f"DOC 转文字失败：{detail or proc.returncode}")
            return proc.stdout.decode("utf-8", errors="ignore")


def _convert_office(data: bytes, suffix: str, target_ext: str) -> bytes:
    converter = shutil.which("soffice") or shutil.which("libreoffice")
    if not converter:
        raise ValueError(f"{suffix} 需要 LibreOffice/soffice 转换后才能解析；建议另存为 .{target_ext} 后上传")
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "input" + suffix)
        with open(src, "wb") as f:
            f.write(data)
        proc = subprocess.run(
            [converter, "--headless", "--convert-to", target_ext, "--outdir", td, src],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        out = os.path.join(td, "input." + target_ext)
        if proc.returncode != 0 or not os.path.exists(out):
            detail = (proc.stderr or proc.stdout or "").strip()
            raise ValueError(f"{suffix} 转换失败：{detail[:200] or proc.returncode}")
        with open(out, "rb") as f:
            return f.read()


def _from_excel(data: bytes) -> str:
    """Excel(.xlsx) 解析：逐工作表把单元格按行制表符拼接。"""
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines = []
    try:
        for ws in wb.worksheets:
            lines.append(f"【工作表 {ws.title}】")
            for row in ws.iter_rows(values_only=True):
                cells = ["" if v is None else str(v) for v in row]
                if any(c.strip() for c in cells):
                    lines.append("\t".join(cells))
    finally:
        wb.close()
    return "\n".join(lines)


def _from_image(data: bytes, filename: str) -> str:
    """图片课件 OCR：走 DashScope Qwen-VL（复用 DASHSCOPE_API_KEY）。"""
    import os
    import tempfile
    from app.config import settings
    if not settings.DASHSCOPE_API_KEY:
        raise ValueError("图片课件需要 OCR：请先配置 DASHSCOPE_API_KEY")
    import dashscope
    from dashscope import MultiModalConversation
    dashscope.api_key = settings.DASHSCOPE_API_KEY
    suffix = os.path.splitext(filename or "")[1] or ".png"
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    try:
        tmp.write(data)
        tmp.close()
        resp = MultiModalConversation.call(
            model=settings.DASHSCOPE_OCR_MODEL,
            messages=[{"role": "user", "content": [
                {"image": "file://" + tmp.name},
                {"text": "请识别图片中的所有文字，按阅读顺序原样输出，不要解释、不要翻译。"},
            ]}],
        )
        if getattr(resp, "status_code", 200) != 200:
            raise ValueError(f"OCR 失败：{getattr(resp, 'message', '') or resp.status_code}")
        content = resp.output["choices"][0]["message"]["content"]
        if isinstance(content, list):
            return "".join(c.get("text", "") for c in content if isinstance(c, dict))
        return str(content)
    finally:
        try:
            os.unlink(tmp.name)
        except Exception:
            pass
