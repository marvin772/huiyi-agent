"""学习整理：知识点自测（单选 + 双重校验）。"""
from typing import List

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_tenant
from app.db import get_db
from app.models import Tenant
from app.services.llm_deepseek import DeepSeekProvider, DeepSeekError

router = APIRouter(tags=["学习整理"])


class QuizRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=16000)
    count: int = Field(5, ge=1, le=12)


class QuizItem(BaseModel):
    question: str
    options: List[str]
    answer: int
    explanation: str = ""
    source: str = ""
    point: str = ""


class QuizResponse(BaseModel):
    items: List[QuizItem] = []
    generated: int = 0
    kept: int = 0
    dropped: int = 0


def _valid_item(raw) -> QuizItem | None:
    """结构化硬校验：恰一正确、选项去重、答案在范围、source 非空（可追溯）。"""
    if not isinstance(raw, dict):
        return None
    q = str(raw.get("question") or "").strip()
    if not q:
        return None
    opts_in = raw.get("options")
    if not isinstance(opts_in, list):
        return None
    # 去重 + 去空，保序
    seen, opts = set(), []
    for o in opts_in:
        s = str(o or "").strip()
        if s and s not in seen:
            seen.add(s)
            opts.append(s)
    if not (3 <= len(opts) <= 5):  # 单选至少 3 个有效选项
        return None
    try:
        ans = int(raw.get("answer"))
    except (TypeError, ValueError):
        return None
    if not (0 <= ans < len(opts)):
        return None
    source = str(raw.get("source") or "").strip()
    if not source:  # 强制 grounding：没出处的题不要
        return None
    return QuizItem(
        question=q[:500],
        options=[o[:300] for o in opts],
        answer=ans,
        explanation=str(raw.get("explanation") or "")[:600],
        source=source[:600],
        point=str(raw.get("point") or "")[:120],
    )


@router.post("/study/quiz", response_model=QuizResponse, summary="知识点自测（单选）")
async def quiz(
    data: QuizRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    provider = DeepSeekProvider(api_key=getattr(tenant, "deepseek_key", None))
    if not provider.is_available():
        raise HTTPException(status_code=400, detail="DeepSeek API Key 未配置，无法出题")
    try:
        result = await provider.generate_quiz(data.content, data.count)
    except DeepSeekError as e:
        raise HTTPException(status_code=502, detail=str(e))
    raw_items = result.get("items") if isinstance(result, dict) else []
    generated = int(result.get("generated") or 0) if isinstance(result, dict) else 0
    kept = [it for it in (_valid_item(r) for r in (raw_items or [])) if it is not None]
    kept = kept[: data.count]
    dropped = max(0, generated - len(kept))
    return QuizResponse(items=kept, generated=generated, kept=len(kept), dropped=dropped)
