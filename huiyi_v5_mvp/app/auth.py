"""API Key 鉴权 + 租户隔离"""
import hashlib
import secrets
import time
from datetime import datetime
from typing import Optional
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.db import get_db
from app.config import settings
from app.models import Tenant, ApiKey


# 声明安全方案，让 Swagger UI 显示 Authorize 按钮
bearer_scheme = HTTPBearer(
    bearerFormat="hyk_xxx",
    description="API Key（格式：hyk_xxx，去 admin.py 创建）",
    auto_error=False,
)

_RATE_BUCKETS: dict[str, tuple[int, int]] = {}


def generate_api_key() -> str:
    """生成形如 hyk_xxxxxxxx 的 API Key"""
    return "hyk_" + secrets.token_urlsafe(32)


# ── 密码哈希（标准库 PBKDF2，不引第三方依赖）──
_PBKDF2_ITERS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERS)
    return f"pbkdf2_sha256${_PBKDF2_ITERS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iters, salt_hex, hash_hex = (stored or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters))
        return secrets.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def _check_rate_limit(token: str) -> None:
    limit = settings.RATE_LIMIT_PER_MINUTE
    if limit <= 0:
        return
    now_minute = int(time.time() // 60)
    bucket_minute, count = _RATE_BUCKETS.get(token, (now_minute, 0))
    if bucket_minute != now_minute:
        bucket_minute, count = now_minute, 0
    count += 1
    _RATE_BUCKETS[token] = (bucket_minute, count)
    if count > limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded: {limit} requests/minute",
        )


async def get_current_tenant(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> Tenant:
    """从 Authorization header 解析 API Key → 返回租户"""
    if not credentials or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing API Key. Expected header: 'Authorization: Bearer hyk_xxx'",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 容错：去除前后空格，以及用户误粘贴的 "Bearer " 前缀
    token = (credentials.credentials or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token.startswith("hyk_"):
        raise HTTPException(status_code=401, detail="Invalid API Key format (must start with 'hyk_')")
    _check_rate_limit(token)

    res = await db.execute(select(ApiKey).where(ApiKey.key == token, ApiKey.is_active == True))
    api_key = res.scalar_one_or_none()
    if not api_key:
        raise HTTPException(status_code=401, detail="Invalid or revoked API Key")

    # 更新最后使用时间（不阻塞主流程）
    api_key.last_used_at = datetime.utcnow()

    res = await db.execute(select(Tenant).where(Tenant.id == api_key.tenant_id))
    tenant = res.scalar_one_or_none()
    if not tenant or not tenant.is_active:
        raise HTTPException(status_code=401, detail="Tenant inactive")

    await db.commit()
    return tenant


async def check_quota(tenant: Tenant, additional_seconds: int = 0) -> None:
    """检查租户音频配额是否充足"""
    if tenant.monthly_audio_seconds_used + additional_seconds > tenant.monthly_audio_seconds_limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Monthly audio quota exceeded. "
                   f"Used: {tenant.monthly_audio_seconds_used}s, "
                   f"Limit: {tenant.monthly_audio_seconds_limit}s",
        )


async def bootstrap_tenant_and_key(db: AsyncSession, name: str, contact_email: Optional[str] = None) -> tuple[Tenant, ApiKey]:
    """为新租户创建初始 API Key（管理工具用）"""
    tenant = Tenant(name=name, contact_email=contact_email)
    db.add(tenant)
    await db.flush()
    key = ApiKey(tenant_id=tenant.id, key=generate_api_key(), name="default")
    db.add(key)
    await db.commit()
    await db.refresh(tenant)
    await db.refresh(key)
    return tenant, key
