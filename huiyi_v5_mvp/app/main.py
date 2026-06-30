"""会意 v5 - 开会 AI API 服务"""
import logging
import shutil
import time
from contextlib import asynccontextmanager
from collections import defaultdict
from fastapi import FastAPI, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from app.config import settings
from app.db import engine, Base
from app.routers import asr, summary, agent, meetings, upload, workspace, mvp, coze, integrations, auth_user, interview, research, study, reports, office

# 触发模型导入（必须在 create_all 之前）
from app import models  # noqa: F401

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)
REQUEST_COUNT: dict[str, int] = defaultdict(int)
REQUEST_ERRORS: dict[str, int] = defaultdict(int)
REQUEST_LATENCY_SECONDS: dict[str, float] = defaultdict(float)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.validate_for_startup()
    if settings.AUTO_CREATE_TABLES:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    else:
        logger.info("AUTO_CREATE_TABLES=false; expecting Alembic-managed schema")
    logger.info("huiyi_v5 started (%s)", settings.VERSION)
    yield
    await engine.dispose()


description = """
**会意 AI API** 是为开会软件（钉钉、飞书、腾讯会议等）提供 AI 能力的后端服务。

## 核心能力

- **`POST /v1/asr`** — 音视频转写（可选豆包语音妙记或 legacy DashScope）
- **`POST /v1/summary`** — 结构化纪要（基于 DeepSeek，提取结论/决策/任务/时间线）

## 鉴权

所有 API 需在 HTTP Header 中携带：

```
Authorization: Bearer hyk_xxxxxxxxxxxx
```

API Key 请联系 [your@email.com] 申请。

## 调用示例（cURL）

```bash
# 1. 提交音频转写
curl -X POST https://api.huiyi.ai/v1/asr \\
  -H "Authorization: Bearer hyk_xxx" \\
  -H "Content-Type: application/json" \\
  -d '{"audio_url":"https://your-cdn.com/meeting.mp3","language":"zh"}'

# → 返回 {"task_id":"asr_a1b2c3", "status":"queued", ...}

# 2. 轮询转写结果
curl https://api.huiyi.ai/v1/asr/asr_a1b2c3 \\
  -H "Authorization: Bearer hyk_xxx"

# 3. 总结
curl -X POST https://api.huiyi.ai/v1/summary \\
  -H "Authorization: Bearer hyk_xxx" \\
  -H "Content-Type: application/json" \\
  -d '{"asr_task_id":"asr_a1b2c3"}'
```
"""

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.VERSION,
    description=description,
    lifespan=lifespan,
    contact={"name": "Huiyi AI", "email": "hello@huiyi.ai"},
    license_info={"name": "Proprietary"},
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def collect_metrics(request, call_next):
    start = time.perf_counter()
    response = await call_next(request)
    path = request.url.path
    key = f"{request.method} {path}"
    REQUEST_COUNT[key] += 1
    REQUEST_LATENCY_SECONDS[key] += time.perf_counter() - start
    if response.status_code >= 400:
        REQUEST_ERRORS[key] += 1
    return response

app.include_router(asr.router, prefix=settings.API_PREFIX)
app.include_router(summary.router, prefix=settings.API_PREFIX)
app.include_router(agent.router, prefix=settings.API_PREFIX)
app.include_router(meetings.router, prefix=settings.API_PREFIX)
app.include_router(upload.router, prefix=settings.API_PREFIX)
app.include_router(workspace.router, prefix=settings.API_PREFIX)
app.include_router(mvp.router, prefix=settings.API_PREFIX)
app.include_router(coze.router, prefix=settings.API_PREFIX)
app.include_router(integrations.router, prefix=settings.API_PREFIX)
app.include_router(auth_user.router, prefix=settings.API_PREFIX)
app.include_router(interview.router, prefix=settings.API_PREFIX)
app.include_router(research.router, prefix=settings.API_PREFIX)
app.include_router(study.router, prefix=settings.API_PREFIX)
app.include_router(reports.router, prefix=settings.API_PREFIX)
app.include_router(office.router, prefix=settings.API_PREFIX)


import os
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

# 挂载 /static 目录给 PWA manifest / sw.js / 图标
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", tags=["元信息"])
async def root():
    return {
        "service": settings.APP_NAME,
        "version": settings.VERSION,
        "docs": "/docs",
        "redoc": "/redoc",
        "chat_ui": "/chat",
    }


@app.get("/chat", include_in_schema=False)
async def chat_ui():
    """直接体验 Agent 的对话界面"""
    return FileResponse(os.path.join(STATIC_DIR, "chat.html"))


@app.get("/health", tags=["元信息"])
async def health():
    return {"status": "ok"}


@app.get("/status", tags=["元信息"])
async def app_status():
    ffmpeg_ready = shutil.which(settings.FFMPEG_BIN) is not None
    ffprobe_ready = shutil.which(settings.FFPROBE_BIN) is not None
    primary_record_configured = (
        bool(settings.DOUBAO_MEMO_APP_KEY and settings.DOUBAO_MEMO_ACCESS_KEY)
        if settings.RECORD_ENGINE == "doubao_memo"
        else bool(settings.DASHSCOPE_API_KEY)
    )
    fallback_asr_configured = bool(settings.DASHSCOPE_API_KEY)
    record_configured = primary_record_configured or (settings.RECORD_ENGINE == "doubao_memo" and fallback_asr_configured)
    return {
        "service": settings.APP_NAME,
        "version": settings.VERSION,
        "environment": settings.APP_ENV,
        "mock_ai": settings.MOCK_AI,
        "providers": {
            "record_engine": settings.RECORD_ENGINE,
            "record": "configured" if record_configured else "missing",
            "asr": "configured" if record_configured else "missing",
            "record_primary": "configured" if primary_record_configured else "missing",
            "record_fallback": "configured" if fallback_asr_configured else "missing",
            "llm": "mock" if settings.MOCK_AI else ("configured" if settings.DEEPSEEK_API_KEY else "missing"),
            "doubao_seed": "configured" if (settings.DOUBAO_SEED_API_KEY or (settings.DOUBAO_SEED_APP_KEY and settings.DOUBAO_SEED_ACCESS_KEY)) else "missing",
        },
        "storage": {
            "backend": settings.STORAGE_BACKEND,
            "s3_bucket": "configured" if settings.S3_BUCKET else "missing",
        },
        "upload": {
            "max_audio_size_mb": settings.MAX_AUDIO_SIZE_MB,
            "split_threshold_seconds": settings.AUDIO_SPLIT_THRESHOLD_SECONDS,
            "ffmpeg": "available" if ffmpeg_ready else "missing",
            "ffprobe": "available" if ffprobe_ready else "missing",
        },
    }


@app.get("/metrics", response_class=PlainTextResponse, tags=["元信息"])
async def metrics():
    lines = [
        "# HELP huiyi_request_total Total HTTP requests by method and path.",
        "# TYPE huiyi_request_total counter",
    ]
    for key, value in sorted(REQUEST_COUNT.items()):
        method, path = key.split(" ", 1)
        lines.append(f'huiyi_request_total{{method="{method}",path="{path}"}} {value}')
    lines += [
        "# HELP huiyi_request_errors_total Total HTTP error responses by method and path.",
        "# TYPE huiyi_request_errors_total counter",
    ]
    for key, value in sorted(REQUEST_ERRORS.items()):
        method, path = key.split(" ", 1)
        lines.append(f'huiyi_request_errors_total{{method="{method}",path="{path}"}} {value}')
    lines += [
        "# HELP huiyi_request_latency_seconds_sum Sum of request latencies by method and path.",
        "# TYPE huiyi_request_latency_seconds_sum counter",
    ]
    for key, value in sorted(REQUEST_LATENCY_SECONDS.items()):
        method, path = key.split(" ", 1)
        lines.append(f'huiyi_request_latency_seconds_sum{{method="{method}",path="{path}"}} {value:.6f}')
    lines += [
        "# HELP huiyi_provider_configured Provider configuration status, 1 means configured.",
        "# TYPE huiyi_provider_configured gauge",
        f'huiyi_provider_configured{{provider="dashscope"}} {1 if settings.DASHSCOPE_API_KEY else 0}',
        f'huiyi_provider_configured{{provider="doubao_memo"}} {1 if settings.DOUBAO_MEMO_APP_KEY and settings.DOUBAO_MEMO_ACCESS_KEY else 0}',
        f'huiyi_provider_configured{{provider="deepseek"}} {1 if settings.DEEPSEEK_API_KEY and not settings.MOCK_AI else 0}',
        f'huiyi_provider_configured{{provider="doubao_seed"}} {1 if settings.DOUBAO_SEED_API_KEY or (settings.DOUBAO_SEED_APP_KEY and settings.DOUBAO_SEED_ACCESS_KEY) else 0}',
        f'huiyi_record_engine{{engine="{settings.RECORD_ENGINE}"}} 1',
        f"huiyi_mock_ai_enabled {1 if settings.MOCK_AI else 0}",
    ]
    return "\n".join(lines) + "\n"


@app.get("/ready", tags=["元信息"])
async def ready():
    record_configured = (
        bool(settings.DOUBAO_MEMO_APP_KEY and settings.DOUBAO_MEMO_ACCESS_KEY)
        if settings.RECORD_ENGINE == "doubao_memo"
        else bool(settings.DASHSCOPE_API_KEY)
    )
    checks = {
        "database": False,
        "record_provider": record_configured,
        "deepseek": bool(settings.DEEPSEEK_API_KEY),
        "upload_sign_key": bool(settings.UPLOAD_SIGN_KEY and settings.UPLOAD_SIGN_KEY != "huiyi-upload-sign-key-change-me"),
    }
    try:
        async with engine.begin() as conn:
            await conn.execute(text("SELECT 1"))
        checks["database"] = True
    except Exception:
        logger.exception("readiness_database_failed")

    ok = all(checks.values()) if settings.APP_ENV.lower() == "production" else checks["database"]
    payload = {"status": "ready" if ok else "not_ready", "checks": checks}
    code = status.HTTP_200_OK if ok else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(payload, status_code=code)
