"""会议纪要总结接口"""
import json
import logging
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.db import get_db
from app.auth import get_current_tenant
from app.models import AsyncTask, Tenant
from app.schemas import SummaryRequest, SummaryResult
from app.services.llm_deepseek import deepseek, DeepSeekError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/summary", tags=["AI 纪要"])


@router.post("", response_model=SummaryResult, summary="生成结构化会议纪要")
async def create_summary(
    data: SummaryRequest,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    """
    根据会议转写文字生成结构化纪要。

    **两种输入方式（二选一）：**
    - `transcript`: 直接传完整文字（最大约 60000 字）
    - `asr_task_id`: 传之前 `/v1/asr` 返回的 task_id，本服务自动取回 transcript

    **同步返回**（无需轮询），通常 5-30 秒内完成，由后端 LLM 推理速度决定。

    **返回字段：**
    - `conclusion`: 会议核心结论
    - `key_decisions`: 关键决策列表
    - `tasks`: 待办任务清单（含负责人/优先级/截止日期）
    - `timeline`: 时间线
    - `next_steps`: 下一步
    - `structure_chart`: 思维导图（树形 JSON，可直接渲染）
    - `tokens_used`: 本次消耗 tokens，用于计费参考
    """
    if not deepseek.is_available():
        raise HTTPException(status_code=503, detail="LLM provider (DeepSeek) not configured. Set DEEPSEEK_API_KEY.")

    # 1. 拿到 transcript
    transcript = data.transcript
    if not transcript and data.asr_task_id:
        res = await db.execute(select(AsyncTask).where(
            AsyncTask.id == data.asr_task_id, AsyncTask.task_type == "asr"
        ))
        asr_task = res.scalar_one_or_none()
        if not asr_task:
            raise HTTPException(status_code=404, detail="ASR task not found")
        if asr_task.tenant_id != tenant.id:
            raise HTTPException(status_code=403, detail="ASR task does not belong to your tenant")
        if asr_task.status != "succeeded":
            raise HTTPException(status_code=400, detail=f"ASR task status is '{asr_task.status}', cannot summarize yet")
        try:
            asr_result = json.loads(asr_task.result_json or "{}")
            transcript = asr_result.get("transcript", "")
        except Exception:
            transcript = ""

    if not transcript or not transcript.strip():
        raise HTTPException(status_code=400, detail="No transcript provided (either `transcript` or `asr_task_id` required)")

    if len(transcript) > 60000:
        raise HTTPException(status_code=400, detail=f"Transcript too long: {len(transcript)} chars (max 60000)")

    # 2. 调 LLM
    try:
        result = await deepseek.summarize(transcript, language=data.language,
                                          custom_instructions=data.custom_instructions)
    except DeepSeekError as e:
        raise HTTPException(status_code=502, detail=f"LLM error: {e}")

    return SummaryResult(**result)
