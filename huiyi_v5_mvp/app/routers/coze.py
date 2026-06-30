"""Coze 友好的 HTTP Agent 入口"""
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_tenant
from app.db import get_db
from app.models import Tenant
from app.services.agent import run_agent

router = APIRouter(prefix="/coze", tags=["Coze 对接"])


class CozeChatRequest(BaseModel):
    query: Optional[str] = Field(None, description="Coze 传入的用户问题")
    message: Optional[str] = Field(None, description="兼容普通 HTTP 调用")
    history: Optional[List[Dict[str, str]]] = Field(default=None, description="可选多轮历史")
    user_id: Optional[str] = Field(None, description="Coze 用户标识，可选")


class CozeChatResponse(BaseModel):
    answer: str
    data: Dict[str, Any] = {}


@router.post("/agent", response_model=CozeChatResponse, summary="Coze HTTP 工具：调用会意 Agent")
@router.post("/agent/", response_model=CozeChatResponse, include_in_schema=False)
@router.post("/agent/chat", response_model=CozeChatResponse, include_in_schema=False)
@router.post("/agent/chat/", response_model=CozeChatResponse, include_in_schema=False)
async def coze_agent(
    req: CozeChatRequest | None = None,
    query: Optional[str] = Query(None, description="兼容 Coze query 传参"),
    user_id: Optional[str] = Query(None, description="兼容 Coze user_id 传参"),
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    req = req or CozeChatRequest()
    message = (req.query or req.message or query or "").strip()
    if not message:
        raise HTTPException(status_code=400, detail="query 或 message 不能为空")

    result = await run_agent(message, db, tenant, conversation_history=req.history or [])
    return CozeChatResponse(
        answer=result.get("reply", ""),
        data={
            "tool_calls": result.get("tool_calls", []),
            "thinking": result.get("thinking", []),
            "user_id": req.user_id or user_id,
        },
    )
