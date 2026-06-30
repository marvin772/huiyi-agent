"""ASR 转写接口"""
import json
import secrets
import asyncio
import logging
import hmac
import hashlib
from datetime import datetime
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
import httpx
from app.db import get_db, AsyncSessionLocal
from app.auth import get_current_tenant
from app.config import settings
from app.models import AsyncTask, Tenant
from app.schemas import AsrCreateRequest, TaskResponse
from app.services.asr_aliyun import aliyun_asr
from app.services.doubao_memo import doubao_memo, DoubaoMemoError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/asr", tags=["语音转写"])


def _gen_task_id(prefix: str = "asr") -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def _record_provider_available() -> bool:
    if settings.RECORD_ENGINE == "doubao_memo":
        return doubao_memo.is_available() or aliyun_asr.is_available()
    return aliyun_asr.is_available()


async def _transcribe_with_record_provider(audio_urls: list[str], language: str) -> dict:
    if settings.RECORD_ENGINE == "doubao_memo":
        if doubao_memo.is_available():
            try:
                result = await doubao_memo.analyze(
                    audio_url=audio_urls[0] if len(audio_urls) == 1 else None,
                    audio_urls=audio_urls if len(audio_urls) > 1 else None,
                    language=language,
                )
                transcript = result.get("transcript", "")
                if transcript.strip():
                    return {
                        "transcript": transcript,
                        "translation": result.get("translation", ""),
                        "duration_seconds": result.get("duration_seconds"),
                        "segments": result.get("segments", []),
                        "parts_count": result.get("parts_count", len(audio_urls)),
                        "summary": result.get("summary"),
                        "engine": "doubao_memo",
                    }
                logger.warning("doubao_memo_empty_fallback_to_aliyun")
            except DoubaoMemoError as e:
                logger.warning("doubao_memo_failed_fallback_to_aliyun err=%s", e)
            except Exception as e:
                logger.warning("doubao_memo_exception_fallback_to_aliyun err=%s", e)
        else:
            logger.warning("doubao_memo_missing_fallback_to_aliyun")
        if not aliyun_asr.is_available():
            raise RuntimeError("豆包语音妙记不可用，且备用阿里云 ASR 未配置")
        result = await (aliyun_asr.transcribe(audio_urls[0], language) if len(audio_urls) == 1 else aliyun_asr.transcribe_batch(audio_urls, language))
        result["engine"] = "aliyun_asr"
        return result
    if len(audio_urls) == 1:
        result = await aliyun_asr.transcribe(audio_urls[0], language)
    else:
        result = await aliyun_asr.transcribe_batch(audio_urls, language)
    result["engine"] = "aliyun_asr"
    return result


async def _task_to_response(task: AsyncTask) -> TaskResponse:
    result = None
    if task.result_json:
        try:
            result = json.loads(task.result_json)
        except Exception:
            result = None
    return TaskResponse(
        task_id=task.id,
        task_type=task.task_type,
        status=task.status,
        poll_url=f"/v1/asr/{task.id}" if task.task_type == "asr" else None,
        created_at=task.created_at,
        updated_at=task.updated_at,
        result=result,
        error_message=task.error_message,
    )


async def _send_webhook(url: str, payload: dict):
    """异步推送 Webhook，带 HMAC 签名（key 用任务 ID 临时方案）"""
    body = json.dumps(payload, ensure_ascii=False).encode()
    sig = hmac.new(settings.WEBHOOK_SIGN_KEY.encode(), body, hashlib.sha256).hexdigest()
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(url, content=body, headers={
                "Content-Type": "application/json",
                "X-Huiyi-Signature": sig,
                "User-Agent": "Huiyi-Webhook/1.0",
            })
    except Exception as e:
        logger.warning("webhook_send_failed url=%s err=%s", url, e)


async def _run_asr_task(task_id: str, audio_urls: list[str], language: str, webhook_url: Optional[str]):
    """后台执行 ASR 任务"""
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(AsyncTask).where(AsyncTask.id == task_id))
        task = res.scalar_one_or_none()
        if not task:
            return
        task.status = "running"
        task.updated_at = datetime.utcnow()
        await db.commit()

    try:
        result = await _transcribe_with_record_provider(audio_urls, language)
        # 写回结果
        async with AsyncSessionLocal() as db:
            res = await db.execute(select(AsyncTask).where(AsyncTask.id == task_id))
            task = res.scalar_one_or_none()
            if not task:
                return
            task.status = "succeeded"
            task.result_json = json.dumps(result, ensure_ascii=False)
            task.audio_seconds = int(result.get("duration_seconds") or 0)
            task.updated_at = datetime.utcnow()
            # 配额扣减
            tenant_res = await db.execute(select(Tenant).where(Tenant.id == task.tenant_id))
            tenant = tenant_res.scalar_one_or_none()
            if tenant and task.audio_seconds:
                tenant.monthly_audio_seconds_used += task.audio_seconds
            await db.commit()
        logger.info("asr_task_done task_id=%s duration=%s", task_id, result.get("duration_seconds"))
    except Exception as e:
        logger.exception("asr_task_failed task_id=%s", task_id)
        async with AsyncSessionLocal() as db:
            res = await db.execute(select(AsyncTask).where(AsyncTask.id == task_id))
            task = res.scalar_one_or_none()
            if task:
                task.status = "failed"
                task.error_message = str(e)
                task.updated_at = datetime.utcnow()
                await db.commit()

    # Webhook 回调（无论成功失败）
    if webhook_url:
        async with AsyncSessionLocal() as db:
            res = await db.execute(select(AsyncTask).where(AsyncTask.id == task_id))
            task = res.scalar_one_or_none()
            if task:
                payload = {
                    "task_id": task.id,
                    "task_type": task.task_type,
                    "status": task.status,
                    "poll_url": f"/v1/asr/{task.id}",
                }
                await _send_webhook(webhook_url, payload)


@router.post("", response_model=TaskResponse, status_code=202, summary="提交转写任务")
async def create_asr(
    data: AsrCreateRequest,
    background: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    """
    提交一段音频做语音识别。

    - **audio_url** 或 **audio_urls** 必须是公网可访问的链接（钉钉/飞书内部文件 URL 或 OSS 链接均可）
    - 返回 `task_id`，可通过 `GET /v1/asr/{task_id}` 轮询结果
    - 或传入 `webhook_url`，转写完成后会主动 POST 到该地址
    - 音频建议 ≤ 25MB，时长建议 ≤ 30 分钟（首期限制）
    """
    if not _record_provider_available():
        if settings.RECORD_ENGINE == "doubao_memo":
            detail = "Record provider unavailable. Set DOUBAO_MEMO_APP_KEY / DOUBAO_MEMO_ACCESS_KEY, or configure fallback DASHSCOPE_API_KEY."
        else:
            detail = "ASR provider (DashScope) not configured. Set DASHSCOPE_API_KEY."
        raise HTTPException(status_code=503, detail=detail)

    audio_urls = [str(u) for u in (data.audio_urls or [])] or [str(data.audio_url)]
    task_id = _gen_task_id("asr")
    task = AsyncTask(
        id=task_id,
        tenant_id=tenant.id,
        task_type="asr",
        status="queued",
        input_json=json.dumps({"audio_urls": audio_urls, "language": data.language}, ensure_ascii=False),
        webhook_url=str(data.webhook_url) if data.webhook_url else None,
    )
    db.add(task)
    await db.commit()
    await db.refresh(task)

    # 后台异步跑（MVP 用 BackgroundTasks；后期替换为 arq+redis）
    background.add_task(_run_asr_task, task_id, audio_urls, data.language,
                        str(data.webhook_url) if data.webhook_url else None)

    return await _task_to_response(task)


@router.get("/{task_id}", response_model=TaskResponse, summary="查询转写任务状态")
async def get_asr(
    task_id: str,
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    """
    查询转写任务状态。

    `status` 字段取值：
    - **queued**: 排队中
    - **running**: 正在转写
    - **succeeded**: 完成，`result` 字段包含 `transcript / duration_seconds / segments`
    - **failed**: 失败，`error_message` 包含原因
    """
    res = await db.execute(select(AsyncTask).where(AsyncTask.id == task_id, AsyncTask.task_type == "asr"))
    task = res.scalar_one_or_none()
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if task.tenant_id != tenant.id:
        raise HTTPException(status_code=403, detail="Task does not belong to your tenant")
    return await _task_to_response(task)
