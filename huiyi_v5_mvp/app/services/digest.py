"""待办每日摘要邮件。

设计取舍（保持简单）：
- 只在「有逾期或今天到期的待办」时才发信，避免每天打扰；进度本身随邮件附带。
- 不在后端内置调度器；用 `python admin.py send-digest` 配合服务器 cron 或外部定时触发即可。
- SMTP 未配置时不报错崩溃，调用方可用 dry-run 先离线看内容。
"""
from __future__ import annotations

import smtplib
from datetime import date, datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from html import escape
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import Tenant, Todo


def _as_date(value) -> Optional[date]:
    if value is None:
        return None
    return value.date() if isinstance(value, datetime) else value


async def compose_tenant_digest(db: AsyncSession, tenant: Tenant, today: Optional[date] = None) -> Optional[Dict[str, Any]]:
    """汇总单个租户的待办进度 + 需关注（逾期/今天到期）列表。无待办返回 None。"""
    today = today or date.today()
    res = await db.execute(select(Todo).where(Todo.tenant_id == tenant.id))
    todos = list(res.scalars())
    total = len(todos)
    if total == 0:
        return None
    done = sum(1 for t in todos if t.status == "done")
    attention: List[Dict[str, Any]] = []
    for t in todos:
        if t.status == "done" or not t.due_date:
            continue
        due = _as_date(t.due_date)
        days = (today - due).days
        if days >= 0:  # 已逾期（>0）或今天到期（=0）
            attention.append({
                "content": t.content,
                "days": days,
                "assignee": t.assignee,
                "priority": t.priority,
            })
    attention.sort(key=lambda x: x["days"], reverse=True)
    return {
        "tenant_name": tenant.name,
        "date": today.isoformat(),
        "total": total,
        "done": done,
        "pct": round(done / total * 100),
        "attention": attention,
    }


def _attention_label(days: int) -> str:
    return "今天到期" if days == 0 else f"已逾期 {days} 天"


def render_digest_email(digest: Dict[str, Any]) -> tuple[str, str, str]:
    """返回 (subject, text_body, html_body)。"""
    att = digest["attention"]
    subject = f"[会意] {digest['date']} 待办提醒：{len(att)} 项需关注"

    lines = [
        f"{digest['tenant_name']} 你好，",
        "",
        f"今日待办进度：{digest['done']}/{digest['total']} 已完成（{digest['pct']}%）。",
        "",
    ]
    if att:
        lines.append("需要关注的待办：")
        for a in att:
            who = f"（{a['assignee']}）" if a.get("assignee") else ""
            lines.append(f"  · {a['content']}{who} — {_attention_label(a['days'])}")
        lines += ["", "建议：逾期 3 天以上的，考虑调整截止时间或把任务拆小。"]
    else:
        lines.append("没有逾期或今天到期的待办，节奏良好。")
    lines += ["", "—— 会意 AI"]

    text_body = "\n".join(lines)
    html_body = (
        '<div style="font-family:system-ui,-apple-system,sans-serif;font-size:14px;color:#2b2b2b">'
        + "<br>".join(escape(line) if line else "&nbsp;" for line in lines)
        + "</div>"
    )
    return subject, text_body, html_body


def smtp_configured() -> bool:
    return bool(settings.SMTP_HOST and settings.SMTP_FROM)


def send_email(
    to_addr: str,
    subject: str,
    text_body: str,
    html_body: str,
    *,
    smtp_factory: Optional[Callable[..., smtplib.SMTP]] = None,
) -> None:
    """通过 SMTP 发送一封 multipart 邮件。SMTP 未配置时抛出明确错误。

    SMTP_USE_SSL=true 时用 SSL-on-connect（465，如 163/QQ）；
    否则用普通连接，SMTP_USE_TLS=true 时再 STARTTLS（587，如 Gmail/Outlook）。
    """
    if not smtp_configured():
        raise RuntimeError("SMTP 未配置：请在 .env 设置 SMTP_HOST / SMTP_FROM（及账号密码）")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = formataddr((settings.SMTP_FROM_NAME or "会意 AI", settings.SMTP_FROM))
    msg["To"] = to_addr
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    if smtp_factory is None:
        smtp_factory = smtplib.SMTP_SSL if settings.SMTP_USE_SSL else smtplib.SMTP
    server = smtp_factory(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20)
    try:
        if not settings.SMTP_USE_SSL and settings.SMTP_USE_TLS:
            server.starttls()
        if settings.SMTP_USER:
            server.login(settings.SMTP_USER, settings.SMTP_PASSWORD)
        server.sendmail(settings.SMTP_FROM, [to_addr], msg.as_string())
    finally:
        try:
            server.quit()
        except Exception:
            pass


async def run_daily_digest(
    db: AsyncSession,
    *,
    dry_run: bool = False,
    today: Optional[date] = None,
) -> Dict[str, int]:
    """遍历所有激活租户，给有逾期/今天到期待办的租户发送摘要。

    dry_run=True 或 SMTP 未配置时只打印不发送。
    """
    res = await db.execute(select(Tenant).where(Tenant.is_active == True))  # noqa: E712
    tenants = list(res.scalars())
    sent = skipped = printed = 0
    can_send = smtp_configured() and not dry_run

    for tenant in tenants:
        digest = await compose_tenant_digest(db, tenant, today=today)
        if not digest or not digest["attention"]:
            skipped += 1
            continue
        subject, text_body, html_body = render_digest_email(digest)
        if not can_send or not tenant.contact_email:
            printed += 1
            reason = "dry-run" if dry_run else ("SMTP 未配置" if not smtp_configured() else "无收件邮箱")
            print(f"[{reason}] -> {tenant.contact_email or '(无邮箱)'}  {subject}")
            print(text_body)
            print("-" * 48)
            continue
        send_email(tenant.contact_email, subject, text_body, html_body)
        sent += 1

    return {"tenants": len(tenants), "sent": sent, "printed": printed, "skipped": skipped}
