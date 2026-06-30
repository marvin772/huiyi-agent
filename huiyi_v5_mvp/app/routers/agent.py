"""Agent 聊天接口 - POST /v1/agent/chat"""
import json
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from app.db import get_db
from app.auth import get_current_tenant
from app.models import Tenant
from app.services.agent import run_agent, run_agent_events

router = APIRouter(prefix="/agent", tags=["Agent 助手"])


class ChatMessage(BaseModel):
    role: str = Field(..., description="user / assistant")
    content: str


class ChatRequest(BaseModel):
    message: str = Field(..., description="本轮用户输入")
    history: Optional[List[ChatMessage]] = Field(default=None, description="多轮对话历史（可选，最多取最后 20 条）")
    scenario: Optional[str] = Field(default=None, description="当前工作流场景：lecture/research/interview/meeting 等")


class ToolCallInfo(BaseModel):
    name: str
    args: Dict[str, Any] = {}
    result: str = ""


class ChatResponse(BaseModel):
    reply: str = Field(..., description="Agent 的最终回答")
    tool_calls: List[ToolCallInfo] = Field(default_factory=list, description="Agent 调用了哪些工具（不含 think）")
    thinking: List[str] = Field(default_factory=list, description="Agent 的思维链")


@router.post("/chat", response_model=ChatResponse, summary="与 Agent 对话")
async def agent_chat(
    req: ChatRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    """
    与会意 Agent 对话。

    Agent 基于 ReAct 架构自主思考、调用工具、反思，
    最终给出回复 + 工具调用过程 + 思维链。

    **典型用法**：
    - 直接粘贴一段会议/课堂文字 → 一键处理
    - 给一个公网音频 URL → 转写 + 总结
    - 自然语言查询："我这周还有哪些作业没交？"
    - 跨次分析："对比最近 3 次例会，哪些任务没完成？"
    """
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="message 不能为空")

    history = [m.model_dump() for m in (req.history or [])]
    result = await run_agent(req.message, db, tenant, conversation_history=history, scenario=req.scenario)
    return ChatResponse(**result)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/chat/stream", summary="与 Agent 对话（SSE 进度流）")
async def agent_chat_stream(
    req: ChatRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="message 不能为空")

    history = [m.model_dump() for m in (req.history or [])]

    async def gen():
        async for item in run_agent_events(req.message, db, tenant, conversation_history=history, scenario=req.scenario):
            event = item.get("event", "message")
            if event == "error":
                yield _sse("error", {"message": item.get("message", "未知错误")})
            else:
                yield _sse(event, item.get("data", {}))

    return StreamingResponse(gen(), media_type="text/event-stream")
