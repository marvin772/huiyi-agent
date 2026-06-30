"""科研阅读：多篇文献对比矩阵。"""
from typing import Dict, List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_tenant
from app.db import get_db
from app.models import Tenant
from app.services.llm_deepseek import DeepSeekProvider, DeepSeekError

router = APIRouter(tags=["科研阅读"])

DIMENSIONS = ["研究问题", "方法与数据", "核心发现", "局限", "可引用观点"]


class PaperIn(BaseModel):
    title: str = Field("", max_length=200)
    content: str = Field(..., min_length=1, max_length=12000)


class MatrixRequest(BaseModel):
    papers: List[PaperIn] = Field(..., min_length=2, max_length=6)


class PaperRow(BaseModel):
    title: str
    cells: Dict[str, str] = {}


class MatrixResponse(BaseModel):
    dimensions: List[str] = DIMENSIONS
    papers: List[PaperRow] = []
    commonalities: List[str] = []
    differences: List[str] = []
    gaps: List[str] = []


def _strlist(v) -> List[str]:
    if not isinstance(v, list):
        return []
    return [str(x).strip() for x in v if x is not None and str(x).strip()][:12]


def _sanitize(d: dict, inputs: List[PaperIn]) -> dict:
    d = d if isinstance(d, dict) else {}
    raw_rows = d.get("papers") if isinstance(d.get("papers"), list) else []
    rows: List[PaperRow] = []
    for i, src in enumerate(inputs):
        raw = raw_rows[i] if i < len(raw_rows) and isinstance(raw_rows[i], dict) else {}
        raw_cells = raw.get("cells") if isinstance(raw.get("cells"), dict) else {}
        cells = {dim: str(raw_cells.get(dim) or "未提及")[:400] for dim in DIMENSIONS}
        title = str(raw.get("title") or src.title or f"文献{i + 1}")[:200]
        rows.append(PaperRow(title=title, cells=cells))
    return {
        "dimensions": DIMENSIONS,
        "papers": rows,
        "commonalities": _strlist(d.get("commonalities")),
        "differences": _strlist(d.get("differences")),
        "gaps": _strlist(d.get("gaps")),
    }


@router.post("/research/matrix", response_model=MatrixResponse, summary="文献对比矩阵")
async def matrix(
    data: MatrixRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    provider = DeepSeekProvider(api_key=getattr(tenant, "deepseek_key", None))
    if not provider.is_available():
        raise HTTPException(status_code=400, detail="DeepSeek API Key 未配置，无法生成对比矩阵")
    try:
        result = await provider.compare_papers([p.model_dump() for p in data.papers], DIMENSIONS)
    except DeepSeekError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return MatrixResponse(**_sanitize(result, data.papers))
