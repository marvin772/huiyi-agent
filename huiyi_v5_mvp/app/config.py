"""v5 配置 - 极简版，全部走环境变量"""
import os
from typing import List

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


class Settings:
    APP_NAME: str = "Huiyi AI API"
    VERSION: str = "5.0.0-m1"
    APP_ENV: str = os.getenv("APP_ENV", "development")
    DEBUG: bool = os.getenv("DEBUG", "false").lower() == "true"
    AUTO_CREATE_TABLES: bool = os.getenv(
        "AUTO_CREATE_TABLES",
        "false" if APP_ENV.lower() == "production" else "true",
    ).lower() == "true"

    # API 前缀
    API_PREFIX: str = "/v1"

    # 数据库（默认 sqlite，生产换 postgresql+asyncpg://）
    DATABASE_URL: str = os.getenv(
        "DATABASE_URL",
        "sqlite+aiosqlite:///./huiyi_v5.db",
    )

    # 阿里云 DashScope（旧 ASR + 图片 OCR）
    DASHSCOPE_API_KEY: str = os.getenv("DASHSCOPE_API_KEY", "")
    DASHSCOPE_ASR_MODEL: str = os.getenv("DASHSCOPE_ASR_MODEL", "paraformer-v2")
    DASHSCOPE_OCR_MODEL: str = os.getenv("DASHSCOPE_OCR_MODEL", "qwen-vl-ocr")  # 图片课件 OCR

    # 录音/视频整理引擎：doubao_memo = 豆包语音妙记一站式转写+总结；legacy = DashScope ASR + DeepSeek 总结
    _DEFAULT_RECORD_ENGINE = (
        "doubao_memo"
        if os.getenv("DOUBAO_MEMO_APP_KEY", "") and os.getenv("DOUBAO_MEMO_ACCESS_KEY", "")
        else "legacy"
    )
    RECORD_ENGINE: str = os.getenv("RECORD_ENGINE", _DEFAULT_RECORD_ENGINE).lower()
    DOUBAO_MEMO_APP_KEY: str = os.getenv("DOUBAO_MEMO_APP_KEY", "")
    DOUBAO_MEMO_ACCESS_KEY: str = os.getenv("DOUBAO_MEMO_ACCESS_KEY", "")
    DOUBAO_MEMO_RESOURCE_ID: str = os.getenv("DOUBAO_MEMO_RESOURCE_ID", "volc.lark.minutes")
    DOUBAO_MEMO_SUBMIT_URL: str = os.getenv(
        "DOUBAO_MEMO_SUBMIT_URL",
        "https://openspeech.bytedance.com/api/v3/auc/lark/submit",
    )
    DOUBAO_MEMO_QUERY_URL: str = os.getenv(
        "DOUBAO_MEMO_QUERY_URL",
        "https://openspeech.bytedance.com/api/v3/auc/lark/query",
    )
    DOUBAO_MEMO_ALL_ACTIVATE: bool = os.getenv("DOUBAO_MEMO_ALL_ACTIVATE", "false").lower() == "true"
    DOUBAO_MEMO_POLL_INTERVAL_SECONDS: float = float(os.getenv("DOUBAO_MEMO_POLL_INTERVAL_SECONDS", "5"))
    DOUBAO_MEMO_MAX_WAIT_SECONDS: int = int(os.getenv("DOUBAO_MEMO_MAX_WAIT_SECONDS", os.getenv("ASR_MAX_WAIT_SECONDS", "600")))
    DOUBAO_MEMO_TIMEOUT_SECONDS: float = float(os.getenv("DOUBAO_MEMO_TIMEOUT_SECONDS", "10"))

    # DeepSeek（总结）
    DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")
    DEEPSEEK_MODEL: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    DEEPSEEK_BASE_URL: str = "https://api.deepseek.com/v1"
    LLM_REQUEST_TIMEOUT_SECONDS: float = float(os.getenv("LLM_REQUEST_TIMEOUT_SECONDS", "90"))
    MOCK_AI: bool = os.getenv("MOCK_AI", "false").lower() == "true"

    # 豆包 Seed / SLM（同项目复用语音妙记 App Key + Access Key；PPTX 封装仍由本地 Agent 完成）
    DOUBAO_SEED_APP_KEY: str = os.getenv(
        "DOUBAO_SEED_APP_KEY",
        os.getenv("DOUBAO_SEED_APP_ID", os.getenv("DOUBAO_APP_ID", os.getenv("DOUBAO_MEMO_APP_KEY", ""))),
    )
    DOUBAO_SEED_ACCESS_KEY: str = os.getenv(
        "DOUBAO_SEED_ACCESS_KEY",
        os.getenv("DOUBAO_SEED_ACCESS_TOKEN", os.getenv("DOUBAO_ACCESS_TOKEN", os.getenv("DOUBAO_MEMO_ACCESS_KEY", ""))),
    )
    DOUBAO_SEED_API_KEY: str = os.getenv("DOUBAO_SEED_API_KEY", os.getenv("ARK_API_KEY", ""))
    DOUBAO_SEED_RESOURCE_ID: str = os.getenv("DOUBAO_SEED_RESOURCE_ID", "Doubao_scene_SLM_Doubao")
    DOUBAO_SEED_BASE_URL: str = os.getenv("DOUBAO_SEED_BASE_URL", "https://ark.cn-beijing.volces.com/api/v3").rstrip("/")
    DOUBAO_SEED_MODEL: str = os.getenv("DOUBAO_SEED_MODEL", os.getenv("DOUBAO_SEED_RESOURCE_ID", "Doubao_scene_SLM_Doubao"))
    DOUBAO_SEED_TIMEOUT_SECONDS: float = float(os.getenv("DOUBAO_SEED_TIMEOUT_SECONDS", "30"))

    # 云中转（桌面版用）：设了 AI_RELAY_URL 后，LLM 改走你的中转服务（OpenAI 兼容端点），
    # 客户端不放真 key，用匿名设备号 DEVICE_TOKEN 鉴权 + 限流。留空 = 直连 DeepSeek（当前行为不变）。
    AI_RELAY_URL: str = os.getenv("AI_RELAY_URL", "").rstrip("/")
    DEVICE_TOKEN: str = os.getenv("DEVICE_TOKEN", "")

    # 单次音频大小上限（MB）。阿里云 paraformer-v2 本身支持 2GB / 12 小时，
    # 200MB 覆盖约 3 小时高品质 MP3 或 16 小时低码率 webm，对个人/学生场景足够。
    MAX_AUDIO_SIZE_MB: int = int(os.getenv("MAX_AUDIO_SIZE_MB", "200"))
    UPLOAD_SIGN_KEY: str = os.getenv("UPLOAD_SIGN_KEY", "huiyi-upload-sign-key-change-me")
    WEBHOOK_SIGN_KEY: str = os.getenv("WEBHOOK_SIGN_KEY", "huiyi-webhook-sign-key-change-me")
    RATE_LIMIT_PER_MINUTE: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "120"))

    # 上传存储：local 适合本地开发，s3 适合生产 OSS/S3 兼容对象存储
    STORAGE_BACKEND: str = os.getenv("STORAGE_BACKEND", "local").lower()
    S3_BUCKET: str = os.getenv("S3_BUCKET", "")
    S3_REGION: str = os.getenv("S3_REGION", "")
    S3_ENDPOINT_URL: str = os.getenv("S3_ENDPOINT_URL", "")
    S3_ACCESS_KEY_ID: str = os.getenv("S3_ACCESS_KEY_ID", "")
    S3_SECRET_ACCESS_KEY: str = os.getenv("S3_SECRET_ACCESS_KEY", "")
    S3_PUBLIC_BASE_URL: str = os.getenv("S3_PUBLIC_BASE_URL", "")
    S3_PRESIGN_TTL_SECONDS: int = int(os.getenv("S3_PRESIGN_TTL_SECONDS", "3600"))
    S3_ADDRESSING_STYLE: str = os.getenv("S3_ADDRESSING_STYLE", "virtual")

    # 长音频切片（秒）
    AUDIO_SPLIT_THRESHOLD_SECONDS: int = int(os.getenv("AUDIO_SPLIT_THRESHOLD_SECONDS", "1800"))
    AUDIO_SPLIT_PART_SECONDS: int = int(os.getenv("AUDIO_SPLIT_PART_SECONDS", "1200"))
    FFMPEG_BIN: str = os.getenv("FFMPEG_BIN", "ffmpeg")
    FFPROBE_BIN: str = os.getenv("FFPROBE_BIN", "ffprobe")

    # ASR 同步等待最长时间（秒）
    ASR_MAX_WAIT_SECONDS: int = int(os.getenv("ASR_MAX_WAIT_SECONDS", "600"))

    # CORS（API 服务一般不需要 CORS，但保留可配置）
    CORS_ORIGINS: List[str] = [x.strip() for x in os.getenv("CORS_ORIGINS", "*").split(",")]

    # 邮件（待办每日摘要推送）。全部留空则只能 dry-run 打印，不发信。
    SMTP_HOST: str = os.getenv("SMTP_HOST", "")
    SMTP_PORT: int = int(os.getenv("SMTP_PORT", "587"))
    SMTP_USER: str = os.getenv("SMTP_USER", "")
    SMTP_PASSWORD: str = os.getenv("SMTP_PASSWORD", "")
    SMTP_FROM: str = os.getenv("SMTP_FROM", "")
    SMTP_FROM_NAME: str = os.getenv("SMTP_FROM_NAME", "会意 AI")
    SMTP_USE_TLS: bool = os.getenv("SMTP_USE_TLS", "true").lower() == "true"     # STARTTLS（587）
    SMTP_USE_SSL: bool = os.getenv("SMTP_USE_SSL", "false").lower() == "true"    # SSL-on-connect（465，如 163/QQ）

    # 出站回传：飞书 / 钉钉群自定义机器人 webhook（把纪要推回群）
    FEISHU_WEBHOOK_URL: str = os.getenv("FEISHU_WEBHOOK_URL", "")
    FEISHU_WEBHOOK_SECRET: str = os.getenv("FEISHU_WEBHOOK_SECRET", "")
    DINGTALK_WEBHOOK_URL: str = os.getenv("DINGTALK_WEBHOOK_URL", "")
    DINGTALK_WEBHOOK_SECRET: str = os.getenv("DINGTALK_WEBHOOK_SECRET", "")

    def validate_for_startup(self) -> None:
        if self.APP_ENV.lower() != "production":
            return
        if self.STORAGE_BACKEND not in {"local", "s3"}:
            raise RuntimeError("STORAGE_BACKEND must be local or s3")
        if self.RECORD_ENGINE not in {"legacy", "doubao_memo"}:
            raise RuntimeError("RECORD_ENGINE must be legacy or doubao_memo")
        if self.RECORD_ENGINE == "doubao_memo":
            if not (self.DOUBAO_MEMO_APP_KEY and self.DOUBAO_MEMO_ACCESS_KEY):
                raise RuntimeError("Production requires DOUBAO_MEMO_APP_KEY and DOUBAO_MEMO_ACCESS_KEY")
        elif not self.DASHSCOPE_API_KEY:
            raise RuntimeError("Production legacy recording requires DASHSCOPE_API_KEY")
        if not self.DEEPSEEK_API_KEY:
            raise RuntimeError("Production requires DEEPSEEK_API_KEY")
        if self.MOCK_AI:
            raise RuntimeError("Production must not use MOCK_AI=true")
        if self.UPLOAD_SIGN_KEY == "huiyi-upload-sign-key-change-me":
            raise RuntimeError("Production requires a strong UPLOAD_SIGN_KEY")
        if self.WEBHOOK_SIGN_KEY == "huiyi-webhook-sign-key-change-me":
            raise RuntimeError("Production requires a strong WEBHOOK_SIGN_KEY")
        if "*" in self.CORS_ORIGINS:
            raise RuntimeError("Production CORS_ORIGINS must not be '*'")
        if self.AUTO_CREATE_TABLES:
            raise RuntimeError("Production requires Alembic migrations; set AUTO_CREATE_TABLES=false")
        if self.STORAGE_BACKEND != "s3":
            raise RuntimeError("Production requires STORAGE_BACKEND=s3")
        if not (self.S3_BUCKET and self.S3_ACCESS_KEY_ID and self.S3_SECRET_ACCESS_KEY):
            raise RuntimeError("Production S3 storage requires S3_BUCKET, S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY")


settings = Settings()
