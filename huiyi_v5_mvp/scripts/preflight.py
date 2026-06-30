"""上线前本地检查：配置、依赖、静态资源。"""
import os
import importlib.util
import shutil
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

ROOT = Path(__file__).resolve().parents[1]


def ok(msg: str) -> None:
    print(f"OK  {msg}")


def warn(msg: str) -> None:
    print(f"WARN {msg}")


def fail(msg: str) -> None:
    print(f"FAIL {msg}")


def env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def main() -> int:
    failed = 0
    app_env = env("APP_ENV", "development")
    production = app_env.lower() == "production"

    checks = {
        "DASHSCOPE_API_KEY": bool(env("DASHSCOPE_API_KEY")),
        "DEEPSEEK_API_KEY": bool(env("DEEPSEEK_API_KEY")),
        "UPLOAD_SIGN_KEY": env("UPLOAD_SIGN_KEY") not in {"", "huiyi-upload-sign-key-change-me", "change-me-to-a-long-random-secret"},
        "WEBHOOK_SIGN_KEY": env("WEBHOOK_SIGN_KEY") not in {"", "huiyi-webhook-sign-key-change-me", "change-me-to-another-long-random-secret"},
        "CORS_ORIGINS": env("CORS_ORIGINS", "*") != "*",
        "MOCK_AI_OFF": env("MOCK_AI", "false").lower() != "true",
        "AUTO_CREATE_TABLES_OFF": env("AUTO_CREATE_TABLES", "false" if production else "true").lower() != "true",
        "STORAGE_BACKEND_S3": env("STORAGE_BACKEND", "local").lower() == "s3",
    }
    for name, passed in checks.items():
        if passed:
            ok(name)
        elif production:
            fail(name)
            failed += 1
        else:
            warn(f"{name} 未满足；development 可继续，production 不可上线")

    storage_backend = env("STORAGE_BACKEND", "local").lower()
    if storage_backend not in {"local", "s3"}:
        fail("STORAGE_BACKEND 只能是 local 或 s3")
        failed += 1
    if storage_backend == "s3":
        s3_required = ["S3_BUCKET", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY"]
        for name in s3_required:
            if env(name):
                ok(name)
            else:
                fail(f"{name} 未配置")
                failed += 1
        if importlib.util.find_spec("boto3"):
            ok("boto3 Python package")
        elif production:
            fail("boto3 Python package 缺失")
            failed += 1
        else:
            warn("boto3 Python package 当前环境未安装；pip install -r requirements.txt 后可使用 S3/OSS 存储")

    for bin_name in [env("FFMPEG_BIN", "ffmpeg"), env("FFPROBE_BIN", "ffprobe")]:
        if shutil.which(bin_name):
            ok(f"{bin_name} 可用")
        elif production:
            fail(f"{bin_name} 不可用")
            failed += 1
        else:
            warn(f"{bin_name} 不可用；长音频自动切片会失败")

    for rel in [
        "app/static/vendor/marked.min.js",
        "app/static/vendor/purify.min.js",
        "app/static/vendor/mermaid.min.js",
        "app/static/vendor/html2canvas.min.js",
    ]:
        path = ROOT / rel
        if path.exists() and path.stat().st_size > 1024:
            ok(rel)
        else:
            fail(f"{rel} 缺失或为空")
            failed += 1

    alembic_files = [
        ROOT / "alembic.ini",
        ROOT / "alembic" / "env.py",
        ROOT / "alembic" / "versions" / "20260531_0001_initial_schema.py",
    ]
    if all(path.exists() for path in alembic_files):
        ok("Alembic migration files")
    else:
        fail("Alembic migration files 缺失")
        failed += 1

    if importlib.util.find_spec("alembic"):
        ok("alembic Python package")
    elif production:
        fail("alembic Python package 缺失")
        failed += 1
    else:
        warn("alembic Python package 当前环境未安装；pip install -r requirements.txt 后再运行迁移")

    db_url = env("DATABASE_URL", "sqlite+aiosqlite:///./huiyi_v5.db")
    if production and db_url.startswith("sqlite"):
        fail("production 不建议使用 SQLite，请使用 PostgreSQL")
        failed += 1
    else:
        ok("DATABASE_URL")

    if failed:
        print(f"\n{failed} 项阻塞上线。")
        return 1
    print("\nPreflight 通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
