"""用户账号：注册 / 登录 / 我的信息 / 设置自己的 DeepSeek key。
登录令牌复用现有 API Key（hyk_xxx）——一个用户对应一个租户，所有业务接口照旧用 get_current_tenant。"""
import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import generate_api_key, hash_password, verify_password, get_current_tenant
from app.db import get_db
from app.models import Tenant, ApiKey, User

router = APIRouter(tags=["账号"])

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class RegisterIn(BaseModel):
    email: str = Field(..., max_length=200)
    password: str = Field(..., min_length=6, max_length=128)


class LoginIn(BaseModel):
    email: str
    password: str


class AuthOut(BaseModel):
    token: str
    email: str
    has_deepseek_key: bool = False


class MeOut(BaseModel):
    email: str
    has_deepseek_key: bool = False
    audio_seconds_used: int = 0
    audio_seconds_limit: int = 0


class DeepSeekKeyIn(BaseModel):
    key: str = Field("", max_length=200)


async def _active_key_for_tenant(db: AsyncSession, tenant_id: int) -> Optional[str]:
    res = await db.execute(select(ApiKey).where(ApiKey.tenant_id == tenant_id, ApiKey.is_active == True))
    k = res.scalars().first()
    return k.key if k else None


@router.post("/auth/register", response_model=AuthOut, summary="注册（邮箱+密码）")
async def register(data: RegisterIn, db: AsyncSession = Depends(get_db)):
    email = data.email.strip().lower()
    if not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="邮箱格式不正确")
    exists = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if exists:
        raise HTTPException(status_code=409, detail="该邮箱已注册，请直接登录")
    tenant = Tenant(name=email, contact_email=email)
    db.add(tenant)
    await db.flush()
    key = ApiKey(tenant_id=tenant.id, key=generate_api_key(), name="default")
    db.add(key)
    user = User(email=email, password_hash=hash_password(data.password), tenant_id=tenant.id)
    db.add(user)
    await db.commit()
    return AuthOut(token=key.key, email=email, has_deepseek_key=False)


@router.post("/auth/login", response_model=AuthOut, summary="登录")
async def login(data: LoginIn, db: AsyncSession = Depends(get_db)):
    email = (data.email or "").strip().lower()
    user = (await db.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if not user or not user.is_active or not verify_password(data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="邮箱或密码不正确")
    token = await _active_key_for_tenant(db, user.tenant_id)
    if not token:  # 兜底：历史用户没有 key 就补一个
        k = ApiKey(tenant_id=user.tenant_id, key=generate_api_key(), name="default")
        db.add(k)
        await db.commit()
        token = k.key
    tenant = (await db.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one_or_none()
    return AuthOut(token=token, email=email, has_deepseek_key=bool(tenant and tenant.deepseek_key))


@router.get("/auth/me", response_model=MeOut, summary="我的信息")
async def me(db: AsyncSession = Depends(get_db), tenant: Tenant = Depends(get_current_tenant)):
    return MeOut(
        email=tenant.contact_email or tenant.name,
        has_deepseek_key=bool(tenant.deepseek_key),
        audio_seconds_used=tenant.monthly_audio_seconds_used or 0,
        audio_seconds_limit=tenant.monthly_audio_seconds_limit or 0,
    )


@router.put("/settings/deepseek_key", summary="设置/清除自己的 DeepSeek key")
async def set_deepseek_key(data: DeepSeekKeyIn, db: AsyncSession = Depends(get_db),
                           tenant: Tenant = Depends(get_current_tenant)):
    key = (data.key or "").strip()
    t = (await db.execute(select(Tenant).where(Tenant.id == tenant.id))).scalar_one_or_none()
    if not t:
        raise HTTPException(status_code=404, detail="租户不存在")
    t.deepseek_key = key or None
    await db.commit()
    return {"has_deepseek_key": bool(t.deepseek_key)}
