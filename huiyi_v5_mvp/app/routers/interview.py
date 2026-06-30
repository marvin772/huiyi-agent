"""面试复盘：简历 × JD 匹配卡。"""
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_tenant
from app.db import get_db
from app.models import Tenant
from app.services.llm_deepseek import DeepSeekProvider, DeepSeekError

router = APIRouter(tags=["面试复盘"])

_VERDICTS = {"强匹配", "可竞争", "差距较大"}


class MatchRequest(BaseModel):
    resume: str = Field(..., min_length=1, max_length=20000)
    jd: str = Field(..., min_length=1, max_length=20000)


class MatchDimension(BaseModel):
    name: str
    score: int = 0
    comment: str = ""
    gap: str = ""


class MatchResponse(BaseModel):
    overall_score: int = 0
    verdict: str = "可竞争"
    summary: str = ""
    dimensions: List[MatchDimension] = []
    strengths: List[str] = []
    gaps: List[str] = []
    missing_keywords: List[str] = []
    actions: List[str] = []


def _clamp(v, lo=0, hi=100) -> int:
    try:
        return max(lo, min(hi, int(round(float(v)))))
    except (TypeError, ValueError):
        return 0


def _strlist(v) -> List[str]:
    if not isinstance(v, list):
        return []
    return [str(x).strip() for x in v if x is not None and str(x).strip()][:12]


def _sanitize(d: dict) -> dict:
    d = d if isinstance(d, dict) else {}
    dims = []
    for raw in (d.get("dimensions") or [])[:8]:
        if not isinstance(raw, dict):
            continue
        dims.append(MatchDimension(
            name=str(raw.get("name") or "维度")[:40],
            score=_clamp(raw.get("score")),
            comment=str(raw.get("comment") or "")[:300],
            gap=str(raw.get("gap") or "")[:300],
        ))
    verdict = str(d.get("verdict") or "").strip()
    if verdict not in _VERDICTS:
        sc = _clamp(d.get("overall_score"))
        verdict = "强匹配" if sc >= 80 else ("可竞争" if sc >= 55 else "差距较大")
    return {
        "overall_score": _clamp(d.get("overall_score")),
        "verdict": verdict,
        "summary": str(d.get("summary") or "")[:600],
        "dimensions": dims,
        "strengths": _strlist(d.get("strengths")),
        "gaps": _strlist(d.get("gaps")),
        "missing_keywords": _strlist(d.get("missing_keywords")),
        "actions": _strlist(d.get("actions")),
    }


@router.post("/interview/match", response_model=MatchResponse, summary="简历×JD 匹配卡")
async def match(
    data: MatchRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    provider = DeepSeekProvider(api_key=getattr(tenant, "deepseek_key", None))
    if not provider.is_available():
        raise HTTPException(status_code=400, detail="DeepSeek API Key 未配置，无法生成匹配卡")
    try:
        result = await provider.match_resume_jd(data.resume, data.jd)
    except DeepSeekError as e:
        raise HTTPException(status_code=502, detail=str(e))
    return MatchResponse(**_sanitize(result))
