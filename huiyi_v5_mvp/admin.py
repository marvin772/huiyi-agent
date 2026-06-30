"""
管理工具：创建租户和 API Key。
用法：
    python admin.py create-tenant "钉钉集成测试" --email test@example.com
    python admin.py list-tenants
    python admin.py list-keys --tenant-id 1
    python admin.py revoke-key hyk_xxx
    python admin.py send-digest --dry-run
"""
import asyncio
import sys
import argparse
from sqlalchemy import select
from app.db import engine, AsyncSessionLocal, Base
from app.models import Tenant, ApiKey
from app.auth import bootstrap_tenant_and_key, generate_api_key


async def ensure_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def cmd_create_tenant(name: str, email: str | None):
    await ensure_db()
    async with AsyncSessionLocal() as db:
        tenant, key = await bootstrap_tenant_and_key(db, name=name, contact_email=email)
        print(f"✅ 租户已创建")
        print(f"   tenant_id: {tenant.id}")
        print(f"   name:      {tenant.name}")
        print(f"   email:     {tenant.contact_email}")
        print(f"   quota:     {tenant.monthly_audio_seconds_limit}s / 月")
        print()
        print(f"🔑 API Key（请妥善保管，不会再次显示）：")
        print(f"   {key.key}")


async def cmd_list_tenants():
    await ensure_db()
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(Tenant))
        for t in res.scalars():
            print(f"#{t.id:<3} {t.name:<30} {t.contact_email or '-':<30} "
                  f"配额: {t.monthly_audio_seconds_used}/{t.monthly_audio_seconds_limit}s "
                  f"{'激活' if t.is_active else '禁用'}")


async def cmd_list_keys(tenant_id: int | None):
    await ensure_db()
    async with AsyncSessionLocal() as db:
        q = select(ApiKey)
        if tenant_id:
            q = q.where(ApiKey.tenant_id == tenant_id)
        res = await db.execute(q)
        for k in res.scalars():
            print(f"#{k.id:<3} tenant={k.tenant_id} {k.key} {k.name:<15} "
                  f"last={k.last_used_at or '-'} {'激活' if k.is_active else '禁用'}")


async def cmd_create_key(tenant_id: int, name: str):
    await ensure_db()
    async with AsyncSessionLocal() as db:
        new_key = ApiKey(tenant_id=tenant_id, key=generate_api_key(), name=name)
        db.add(new_key)
        await db.commit()
        await db.refresh(new_key)
        print(f"✅ 新 API Key: {new_key.key}")


async def cmd_revoke_key(key: str):
    await ensure_db()
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(ApiKey).where(ApiKey.key == key))
        k = res.scalar_one_or_none()
        if not k:
            print("❌ Key 不存在"); return
        k.is_active = False
        await db.commit()
        print(f"✅ Key {key} 已禁用")


async def cmd_send_digest(dry_run: bool):
    await ensure_db()
    async with AsyncSessionLocal() as db:
        from app.services.digest import run_daily_digest
        result = await run_daily_digest(db, dry_run=dry_run)
        print(f"✅ 完成：发送 {result['sent']}，打印 {result['printed']}，"
              f"跳过 {result['skipped']}（共 {result['tenants']} 个租户）")


def main():
    p = argparse.ArgumentParser(prog="admin", description="Huiyi v5 管理工具")
    sub = p.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("create-tenant", help="创建租户并签发首个 API Key")
    p1.add_argument("name"); p1.add_argument("--email", default=None)

    sub.add_parser("list-tenants", help="列出所有租户")

    p3 = sub.add_parser("list-keys", help="列出 API Keys")
    p3.add_argument("--tenant-id", type=int, default=None)

    p4 = sub.add_parser("create-key", help="给指定租户创建新 API Key")
    p4.add_argument("tenant_id", type=int); p4.add_argument("--name", default="default")

    p5 = sub.add_parser("revoke-key", help="禁用 API Key")
    p5.add_argument("key")

    p6 = sub.add_parser("send-digest", help="发送每日待办摘要邮件（建议用 cron 每早触发）")
    p6.add_argument("--dry-run", action="store_true", help="只打印内容不真正发信")

    args = p.parse_args()

    if args.cmd == "create-tenant":
        asyncio.run(cmd_create_tenant(args.name, args.email))
    elif args.cmd == "list-tenants":
        asyncio.run(cmd_list_tenants())
    elif args.cmd == "list-keys":
        asyncio.run(cmd_list_keys(args.tenant_id))
    elif args.cmd == "create-key":
        asyncio.run(cmd_create_key(args.tenant_id, args.name))
    elif args.cmd == "revoke-key":
        asyncio.run(cmd_revoke_key(args.key))
    elif args.cmd == "send-digest":
        asyncio.run(cmd_send_digest(args.dry_run))


if __name__ == "__main__":
    main()
