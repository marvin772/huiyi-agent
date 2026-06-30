"""出站回传：把会议纪要推送到飞书 / 钉钉群（自定义机器人 webhook）。

只需在群里建「自定义机器人」拿到 webhook 地址（可选加签密钥），无需应用注册。
飞书/钉钉签名算法不同，分别实现。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
import urllib.parse
from typing import Any, Dict, Optional

from app.config import settings


def build_meeting_text(payload: Dict[str, Any], share_url: Optional[str] = None) -> str:
    m, s = payload["meeting"], payload["summary"]
    lines = [f"【会意纪要】{m.title}"]
    if s and s.conclusion:
        lines.append("结论：" + s.conclusion)
    if payload["key_decisions"]:
        lines.append("决策：" + "；".join(str(d) for d in payload["key_decisions"]))
    if payload["tasks"]:
        lines.append("待办：")
        for t in payload["tasks"]:
            due = t.due_date.strftime("%m-%d") if t.due_date else "未定"
            lines.append(f"· {t.content}（{t.assignee or '未分配'} / {due} / {t.priority}）")
    if share_url:
        lines.append("详情：" + share_url)
    return "\n".join(lines)


def dingtalk_signed_url(url: str, secret: Optional[str]) -> str:
    if not secret:
        return url
    ts = str(round(time.time() * 1000))
    digest = hmac.new(secret.encode(), f"{ts}\n{secret}".encode(), hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest))
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}timestamp={ts}&sign={sign}"


def feishu_sign(secret: str, timestamp: str) -> str:
    digest = hmac.new(f"{timestamp}\n{secret}".encode(), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


async def send_dingtalk(text: str, url: Optional[str] = None, secret: Optional[str] = None) -> bool:
    import httpx
    url = url or settings.DINGTALK_WEBHOOK_URL
    secret = secret if secret is not None else settings.DINGTALK_WEBHOOK_SECRET
    if not url:
        raise RuntimeError("钉钉 webhook 未配置（DINGTALK_WEBHOOK_URL）")
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(dingtalk_signed_url(url, secret), json={"msgtype": "text", "text": {"content": text}})
        r.raise_for_status()
        data = r.json()
    if data.get("errcode") not in (0, None):
        raise RuntimeError(f"钉钉返回错误：{data}")
    return True


async def send_feishu(text: str, url: Optional[str] = None, secret: Optional[str] = None) -> bool:
    import httpx
    url = url or settings.FEISHU_WEBHOOK_URL
    secret = secret if secret is not None else settings.FEISHU_WEBHOOK_SECRET
    if not url:
        raise RuntimeError("飞书 webhook 未配置（FEISHU_WEBHOOK_URL）")
    body: Dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
    if secret:
        ts = str(int(time.time()))
        body["timestamp"] = ts
        body["sign"] = feishu_sign(secret, ts)
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(url, json=body)
        r.raise_for_status()
        data = r.json()
    if data.get("StatusCode") not in (0, None) and data.get("code") not in (0, None):
        raise RuntimeError(f"飞书返回错误：{data}")
    return True
