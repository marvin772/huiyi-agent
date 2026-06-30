"""音频上传接口 - 用户从浏览器直接录音或上传文件后用"""
import os
import hmac
import hashlib
import json
import mimetypes
import time
import secrets
import subprocess
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
from app.config import settings
from app.auth import get_current_tenant, bearer_scheme
from app.db import get_db
from app.models import Tenant, Meeting

router = APIRouter(tags=["上传"])

UPLOAD_DIR = "./data/uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)
MAX_SIZE = settings.MAX_AUDIO_SIZE_MB * 1024 * 1024
ALLOWED_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".mp4", ".webm", ".aac"}


def _s3_client():
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise HTTPException(status_code=503, detail="boto3 未安装，无法使用 S3/OSS 存储")
    return boto3.client(
        "s3",
        region_name=settings.S3_REGION or None,
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        aws_access_key_id=settings.S3_ACCESS_KEY_ID or None,
        aws_secret_access_key=settings.S3_SECRET_ACCESS_KEY or None,
        config=Config(s3={"addressing_style": settings.S3_ADDRESSING_STYLE}),
    )


def _s3_key(file_id: str) -> str:
    if not file_id.startswith("t"):
        raise HTTPException(status_code=400, detail="Invalid file_id")
    tenant_part = file_id.split("_", 1)[0]
    return f"uploads/{tenant_part}/{file_id}"


def _make_s3_url(file_id: str, path: str, content_type: str) -> str:
    if not settings.S3_BUCKET:
        raise HTTPException(status_code=503, detail="S3_BUCKET 未配置，无法上传对象存储")
    key = _s3_key(file_id)
    client = _s3_client()
    try:
        client.upload_file(
            path,
            settings.S3_BUCKET,
            key,
            ExtraArgs={"ContentType": content_type or "application/octet-stream"},
        )
        if settings.S3_PUBLIC_BASE_URL:
            base = settings.S3_PUBLIC_BASE_URL.rstrip("/")
            return f"{base}/{key}"
        return client.generate_presigned_url(
            "get_object",
            Params={"Bucket": settings.S3_BUCKET, "Key": key},
            ExpiresIn=settings.S3_PRESIGN_TTL_SECONDS,
        )
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"对象存储上传失败：{str(e)[:200]}")


def _make_audio_url(request: Request, file_id: str, path: str, content_type: str) -> str:
    if settings.STORAGE_BACKEND == "local":
        return _make_signed_url(request, file_id)
    if settings.STORAGE_BACKEND == "s3":
        return _make_s3_url(file_id, path, content_type)
    raise HTTPException(status_code=500, detail="未知 STORAGE_BACKEND")

class UploadResponse(BaseModel):
    file_id: str
    title: str
    audio_url: str
    audio_urls: List[str] = Field(default_factory=list)
    meeting_id: Optional[int] = None
    status: str = "pending"
    source_type: str = "meeting"
    size_bytes: int
    estimated_seconds: Optional[int] = None
    duration_seconds: Optional[float] = None
    parts_count: int = 1


def _scene_for_scenario(scenario: str) -> str:
    return "student" if scenario in {"auto", "lecture", "research", "interview"} else "organization"


def _make_signed_url(request: Request, file_id: str, ttl_seconds: int = 86400) -> str:
    """生成临时签名的下载 URL，让阿里云 ASR 能访问本地文件"""
    expires = int(time.time()) + ttl_seconds
    msg = f"{file_id}:{expires}".encode()
    sig = hmac.new(settings.UPLOAD_SIGN_KEY.encode(), msg, hashlib.sha256).hexdigest()[:32]
    # 用 request.base_url 构造完整 URL
    base = str(request.base_url).rstrip("/")
    return f"{base}/v1/upload/{file_id}?expires={expires}&sig={sig}"


def _probe_duration_seconds(path: str) -> Optional[float]:
    try:
        proc = subprocess.run(
            [
                settings.FFPROBE_BIN,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "json",
                path,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        raise HTTPException(status_code=503, detail="ffprobe 未安装，无法检测长音频时长")
    except subprocess.CalledProcessError:
        return None
    try:
        duration = float(json.loads(proc.stdout)["format"]["duration"])
        return round(duration, 2) if duration > 0 else None
    except Exception:
        return None


def _split_audio_file(path: str, tenant_dir: str, file_id: str, ext: str) -> list[str]:
    stem = os.path.splitext(file_id)[0]
    out_pattern = os.path.join(tenant_dir, f"{stem}_part%03d{ext}")
    try:
        subprocess.run(
            [
                settings.FFMPEG_BIN,
                "-y",
                "-i", path,
                "-f", "segment",
                "-segment_time", str(settings.AUDIO_SPLIT_PART_SECONDS),
                "-reset_timestamps", "1",
                "-c", "copy",
                out_pattern,
            ],
            check=True,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        raise HTTPException(status_code=503, detail="ffmpeg 未安装，无法切分长音频")
    except subprocess.CalledProcessError as e:
        detail = (e.stderr or e.stdout or "ffmpeg split failed").strip()
        raise HTTPException(status_code=500, detail=f"音频切片失败：{detail[:300]}")

    part_ids = []
    for name in sorted(os.listdir(tenant_dir)):
        if name.startswith(f"{stem}_part") and name.endswith(ext):
            part_ids.append(name)
    if not part_ids:
        raise HTTPException(status_code=500, detail="音频切片失败：未生成切片文件")
    return part_ids


@router.post("/upload", response_model=UploadResponse, summary="上传音频文件")
async def upload_audio(
    request: Request,
    file: UploadFile = File(..., description="音频文件（mp3/wav/m4a/webm 等）"),
    title: str = Form(..., description="标题，例如「Q3 周会」「数据结构第3章」"),
    scenario: str = Form("meeting", description="meeting / auto / lecture / research / interview / discussion / other"),
    db: AsyncSession = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
):
    """
    上传一段音频文件。返回一个临时签名 URL，可以传给 /v1/asr 或 /v1/agent/chat 让 Agent 处理。

    限制：
    - 最大 25MB（默认）
    - 仅音频/视频格式
    """
    # 校验扩展名
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED_EXT:
        raise HTTPException(status_code=400,
                            detail=f"不支持的格式 {ext}。仅允许：{sorted(ALLOWED_EXT)}")

    # 读全部内容（多 chunks 处理省略，MVP 用一次读）
    content = await file.read()
    if len(content) > MAX_SIZE:
        raise HTTPException(status_code=413,
                            detail=f"文件过大 {len(content)/1024/1024:.1f}MB，上限 {settings.MAX_AUDIO_SIZE_MB}MB")
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="文件为空")

    # 存储：tenant 隔离 + 随机文件名
    tenant_dir = os.path.join(UPLOAD_DIR, f"tenant_{tenant.id}")
    os.makedirs(tenant_dir, exist_ok=True)
    file_id = f"t{tenant.id}_{int(time.time())}_{secrets.token_hex(6)}{ext}"
    path = os.path.join(tenant_dir, file_id)
    with open(path, "wb") as f:
        f.write(content)

    # 粗略估算音频时长（按 16kHz / 16bit / 1ch 估）
    est_sec = max(1, len(content) // (16000 * 2))
    try:
        duration = _probe_duration_seconds(path)
    except HTTPException:
        if est_sec > settings.AUDIO_SPLIT_THRESHOLD_SECONDS:
            raise
        duration = None
    part_ids = [file_id]
    if duration and duration > settings.AUDIO_SPLIT_THRESHOLD_SECONDS:
        part_ids = _split_audio_file(path, tenant_dir, file_id, ext)

    content_type = file.content_type or mimetypes.guess_type(path)[0] or "application/octet-stream"
    audio_urls = [
        _make_audio_url(request, pid, os.path.join(tenant_dir, pid), content_type)
        for pid in part_ids
    ]
    clean_scenario = scenario if scenario in {"meeting", "auto", "lecture", "research", "interview", "discussion", "other"} else "meeting"
    record = Meeting(
        tenant_id=tenant.id,
        title=title,
        audio_url=audio_urls[0],
        status="pending",
        scene=_scene_for_scenario(clean_scenario),
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)

    return UploadResponse(
        file_id=file_id,
        title=title,
        audio_url=audio_urls[0],
        audio_urls=audio_urls,
        meeting_id=record.id,
        status=record.status,
        source_type=clean_scenario,
        size_bytes=len(content),
        estimated_seconds=est_sec,
        duration_seconds=duration,
        parts_count=len(audio_urls),
    )


@router.get("/upload/{file_id}", include_in_schema=False)
async def serve_audio(file_id: str, expires: int = 0, sig: str = ""):
    """带签名的临时下载端点 - 供阿里云 ASR 访问"""
    if settings.STORAGE_BACKEND != "local":
        raise HTTPException(status_code=404, detail="Local upload serving is disabled")
    # 校验签名
    if not expires or not sig:
        raise HTTPException(status_code=403, detail="Missing signature")
    if int(time.time()) > expires:
        raise HTTPException(status_code=403, detail="URL expired")
    msg = f"{file_id}:{expires}".encode()
    expected = hmac.new(settings.UPLOAD_SIGN_KEY.encode(), msg, hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(sig, expected):
        raise HTTPException(status_code=403, detail="Invalid signature")

    # 从 file_id 解析 tenant_id
    if not file_id.startswith("t"):
        raise HTTPException(status_code=400, detail="Invalid file_id")
    try:
        tenant_id = int(file_id.split("_")[0][1:])
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid file_id")

    path = os.path.join(UPLOAD_DIR, f"tenant_{tenant_id}", file_id)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="File not found")

    media_type = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type)
