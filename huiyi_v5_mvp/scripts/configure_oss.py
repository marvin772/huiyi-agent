"""Interactive OSS/S3 setup for local Huiyi."""
from __future__ import annotations

import getpass
import os
import secrets
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = Path(os.getenv("HUIYI_ENV_PATH", ROOT / ".env"))

WEAK_SECRETS = {
    "",
    "huiyi-upload-sign-key-change-me",
    "huiyi-webhook-sign-key-change-me",
    "change-me-to-a-long-random-secret",
    "change-me-to-another-long-random-secret",
}


def load_env(path: Path) -> tuple[list[str], dict[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    values: dict[str, str] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        values[key.strip()] = value.strip()
    return lines, values


def prompt(name: str, current: str = "", default: str = "", secret: bool = False) -> str:
    suffix = ""
    if current:
        suffix = " [已配置，回车保留]"
    elif default:
        suffix = f" [{default}]"
    question = f"{name}{suffix}: "
    answer = getpass.getpass(question) if secret else input(question)
    if answer:
        return answer.strip()
    return current or default


def upsert_env(lines: list[str], updates: dict[str, str]) -> list[str]:
    remaining = dict(updates)
    result: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in remaining:
                result.append(f"{key}={remaining.pop(key)}")
                continue
        result.append(line)

    if remaining:
        if result and result[-1].strip():
            result.append("")
        result.append("# OSS/S3 对象存储：用于真实课堂/会议录音转写")
        for key, value in remaining.items():
            result.append(f"{key}={value}")
    return result


def token() -> str:
    return secrets.token_urlsafe(48)


def main() -> int:
    print("会意 OSS/S3 配置向导")
    print("只会更新本机 .env；密钥不会显示在屏幕上。")
    print(f".env 路径：{ENV_PATH}\n")

    lines, values = load_env(ENV_PATH)

    region = prompt("S3_REGION / 阿里云 OSS 区域", values.get("S3_REGION", ""), "oss-cn-hangzhou")
    endpoint_default = f"https://{region}.aliyuncs.com" if region.startswith("oss-") else ""
    updates = {
        "STORAGE_BACKEND": "s3",
        "S3_BUCKET": prompt("S3_BUCKET / OSS Bucket 名称", values.get("S3_BUCKET", "")),
        "S3_REGION": region,
        "S3_ENDPOINT_URL": prompt("S3_ENDPOINT_URL / OSS Endpoint", values.get("S3_ENDPOINT_URL", ""), endpoint_default),
        "S3_ACCESS_KEY_ID": prompt("S3_ACCESS_KEY_ID / AccessKey ID", values.get("S3_ACCESS_KEY_ID", ""), secret=True),
        "S3_SECRET_ACCESS_KEY": prompt("S3_SECRET_ACCESS_KEY / AccessKey Secret", values.get("S3_SECRET_ACCESS_KEY", ""), secret=True),
        "S3_PUBLIC_BASE_URL": prompt("S3_PUBLIC_BASE_URL / 公共访问域名，可留空", values.get("S3_PUBLIC_BASE_URL", "")),
        "S3_PRESIGN_TTL_SECONDS": prompt("S3_PRESIGN_TTL_SECONDS / 临时访问有效秒数", values.get("S3_PRESIGN_TTL_SECONDS", ""), "3600"),
        "MAX_AUDIO_SIZE_MB": values.get("MAX_AUDIO_SIZE_MB", "200") or "200",
    }

    if values.get("UPLOAD_SIGN_KEY", "") in WEAK_SECRETS:
        updates["UPLOAD_SIGN_KEY"] = token()
    if values.get("WEBHOOK_SIGN_KEY", "") in WEAK_SECRETS:
        updates["WEBHOOK_SIGN_KEY"] = token()

    missing = [key for key in ["S3_BUCKET", "S3_ENDPOINT_URL", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"] if not updates[key]]
    if missing:
        print("\n未写入：以下必填项为空：")
        for key in missing:
            print(f"- {key}")
        return 1

    ENV_PATH.write_text("\n".join(upsert_env(lines, updates)) + "\n", encoding="utf-8")
    print("\nOSS/S3 配置已写入 .env。")
    print("下一步：双击“启动会意.command”或“会意.app”。")
    print("启动器检测到 STORAGE_BACKEND=s3 后，会直接打开本地页面，录音文件走 OSS。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
