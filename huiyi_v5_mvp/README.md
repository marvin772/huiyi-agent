# 会意 v5 - AI 开会 API 服务

一套对外提供 **音频转写 + AI 纪要总结** 能力的 SaaS API，专为对接钉钉/飞书/腾讯会议等已有开会平台设计。

**v5 m5 MVP** —— API Key 鉴权、租户隔离、ASR/总结/Agent、上传录音、长音频切片、Agent SSE 进度流、聊天 UI/PWA。

---

## 快速上手（本地启动 5 分钟）

```bash
# 1. 安装
pip install -r requirements.txt

# 2. 配置环境变量
cp .env.example .env
# 编辑 .env，填入 DOUBAO_MEMO_APP_KEY、DOUBAO_MEMO_ACCESS_KEY、DEEPSEEK_API_KEY、UPLOAD_SIGN_KEY

# 3. 启动
uvicorn app.main:app --port 8000 --reload
# 本地 development 默认会自动建表；也可以手动执行：alembic upgrade head

# 4. 创建一个测试租户和 API Key（新开终端）
python admin.py create-tenant "测试租户" --email me@test.com
# → 输出 hyk_xxxxxxxxxx，复制下来

# 5. 调试
# 打开 http://localhost:8000/docs（Swagger UI）
# 点右上角 Authorize → 输入：Bearer hyk_xxx
```

## 调用示例

### MVP 一键处理文字并入库
```bash
curl -X POST http://localhost:8000/v1/mvp/text \
  -H "Authorization: Bearer hyk_xxx" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "经济学课堂 Week 1",
    "content": "今天讲机会成本和边际收益...",
    "scenario": "lecture",
    "tags": ["经济学", "复习"]
  }'
```

### MVP 一键处理音频并入库
```bash
curl -X POST http://localhost:8000/v1/mvp/audio \
  -H "Authorization: Bearer hyk_xxx" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "产品周会",
    "audio_url": "https://your-bucket.oss-cn-hangzhou.aliyuncs.com/meeting.mp3",
    "language": "zh",
    "scenario": "meeting",
    "tags": ["产品", "周会"]
  }'
```

### Coze HTTP 工具入口
把会意部署成公网 HTTPS 后，在 Coze 里配置一个 HTTP 工具：

- Method: `POST`
- URL: `https://你的域名/v1/coze/agent`
- Header: `Authorization: Bearer hyk_xxx`
- Body:

```json
{
  "query": "{{用户输入}}",
  "user_id": "{{user_id}}"
}
```

接口会返回：

```json
{
  "answer": "Agent 的回答",
  "data": {
    "tool_calls": [],
    "thinking": [],
    "user_id": "..."
  }
}
```

### 转写
```bash
curl -X POST http://localhost:8000/v1/asr \
  -H "Authorization: Bearer hyk_xxx" \
  -H "Content-Type: application/json" \
  -d '{
    "audio_url": "https://your-bucket.oss-cn-hangzhou.aliyuncs.com/meeting.mp3",
    "language": "zh"
  }'
```

返回：
```json
{
  "task_id": "asr_a1b2c3d4",
  "task_type": "asr",
  "status": "queued",
  "poll_url": "/v1/asr/asr_a1b2c3d4",
  "created_at": "...",
  "updated_at": "..."
}
```

### 查询转写结果
```bash
curl http://localhost:8000/v1/asr/asr_a1b2c3d4 \
  -H "Authorization: Bearer hyk_xxx"
```

### 总结
```bash
curl -X POST http://localhost:8000/v1/summary \
  -H "Authorization: Bearer hyk_xxx" \
  -H "Content-Type: application/json" \
  -d '{"asr_task_id": "asr_a1b2c3d4"}'
```

返回结构化纪要：
```json
{
  "conclusion": "团队决定下周三上线 v5...",
  "key_decisions": ["v5 上线时间定为周三", "压测必须先完成"],
  "tasks": [
    {"content": "完成压测脚本", "assignee": "张三", "due_date": "2026-06-15", "priority": "high"}
  ],
  "timeline": [...],
  "next_steps": "...",
  "structure_chart": {...},
  "tokens_used": 4521
}
```

## 项目结构

```
huiyi_v5/
├── app/
│   ├── main.py             # FastAPI 入口
│   ├── config.py           # 配置
│   ├── db.py               # SQLAlchemy
│   ├── auth.py             # API Key 鉴权
│   ├── models.py           # Tenant / ApiKey / AsyncTask
│   ├── schemas.py          # Pydantic 请求/响应
│   ├── routers/
│   │   ├── asr.py
│   │   └── summary.py
│   └── services/
│       ├── asr_aliyun.py   # legacy 阿里云 Paraformer
│       ├── doubao_memo.py  # 豆包语音妙记：转写 + 总结 + 章节 + 待办
│       └── llm_deepseek.py # DeepSeek 总结
├── admin.py                # 命令行管理工具
├── tests/                  # 端到端测试
├── Dockerfile
├── requirements.txt
└── .env.example
```

## Docker 启动

```bash
docker build -t huiyi-v5 .
docker run -d -p 8000:8000 --env-file .env --name huiyi-v5 huiyi-v5

# 创建租户
docker exec huiyi-v5 python admin.py create-tenant "钉钉" --email dingtalk@test.com
```

## 生产上线最小清单

上线前必须准备：

| 项 | 用途 | 必填 |
|----|------|------|
| `HUIYI_DOMAIN` | Caddy 自动 HTTPS 使用的公网域名 | 使用 `docker-compose.prod.yml` 时必填 |
| `RECORD_ENGINE` | 音视频整理引擎：`doubao_memo` / `legacy` | 推荐 `doubao_memo` |
| `DOUBAO_MEMO_APP_KEY` / `DOUBAO_MEMO_ACCESS_KEY` | 豆包语音妙记：音视频转写、总结、章节、待办 | 使用 `doubao_memo` 时必填 |
| `DASHSCOPE_API_KEY` | legacy 阿里云百炼 Paraformer ASR；图片课件 OCR 仍会复用 | 使用 `legacy` 或图片 OCR 时必填 |
| `DEEPSEEK_API_KEY` | DeepSeek 纪要总结和 Agent 推理 | 是 |
| `UPLOAD_SIGN_KEY` | 上传文件临时访问 URL 的 HMAC 签名 | 是，必须随机长字符串 |
| `WEBHOOK_SIGN_KEY` | ASR webhook 回调的 HMAC 签名 | 是，必须随机长字符串 |
| `POSTGRES_PASSWORD` | docker-compose 里的 PostgreSQL 密码 | 使用 compose 时必填 |
| `STORAGE_BACKEND` | 上传存储后端，生产用 `s3` | 是 |
| `S3_BUCKET` / `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | S3/OSS 兼容对象存储 | 生产必填 |
| `S3_ENDPOINT_URL` | OSS、MinIO 等 S3 兼容 endpoint | 使用非 AWS S3 时必填 |
| 域名 + HTTPS 证书 | 让浏览器录音和阿里云 ASR 可访问上传文件 | 生产必需 |

推荐生产环境变量。可以先生成随机密钥：

```bash
python scripts/generate_secrets.py
```

然后填入 `.env`：

```bash
HUIYI_DOMAIN=api.example.com
APP_ENV=production
RECORD_ENGINE=doubao_memo
DOUBAO_MEMO_APP_KEY=...
DOUBAO_MEMO_ACCESS_KEY=...
DEEPSEEK_API_KEY=sk-...
UPLOAD_SIGN_KEY=<用 secrets.token_urlsafe(48) 生成>
WEBHOOK_SIGN_KEY=<再生成一个不同的随机值>
CORS_ORIGINS=https://你的域名
POSTGRES_PASSWORD=<强密码>
RATE_LIMIT_PER_MINUTE=120
AUTO_CREATE_TABLES=false
STORAGE_BACKEND=s3
S3_BUCKET=<对象存储 bucket>
S3_REGION=<区域，可选>
S3_ENDPOINT_URL=<OSS/S3 endpoint，AWS S3 可留空>
S3_ACCESS_KEY_ID=<对象存储 access key>
S3_SECRET_ACCESS_KEY=<对象存储 secret key>
```

用 Docker Compose 启动 API + PostgreSQL：

```bash
cp .env.example .env
# 编辑 .env，填完上面的 key 和域名
docker compose up -d --build
# compose 会在 API 启动前自动执行 alembic upgrade head
docker compose exec api python admin.py create-tenant "默认租户" --email you@example.com
```

单服务器 HTTPS 试用部署可以直接用生产 compose：

```bash
cp deploy/production.env.example .env
python scripts/generate_secrets.py
# 把输出的密钥、真实 API key、HUIYI_DOMAIN、CORS_ORIGINS、S3 配置填进 .env
python scripts/deploy_doctor.py --env-file .env --compose-file docker-compose.prod.yml
docker compose -f docker-compose.prod.yml --env-file .env up -d --build
docker compose -f docker-compose.prod.yml exec api python admin.py create-tenant "默认租户" --email you@example.com
```


### HTTPS 反向代理

仓库内提供了 Caddy 示例。若使用 `docker-compose.prod.yml`，会自动读取 `deploy/Caddyfile.docker`；手动安装 Caddy 时可用下面的示例：

```bash
# 服务器上安装 Caddy 后
sudo cp deploy/Caddyfile.example /etc/caddy/Caddyfile
# 把 api.example.com 改成你的域名，并确认 DNS 已指向服务器
sudo systemctl reload caddy
```

Caddy 会自动申请和续期 HTTPS 证书。生产浏览器录音、PWA、对象存储预签名 URL 都建议走 HTTPS 域名。

### 部署后冒烟测试

创建租户拿到 `hyk_...` 后，在本机或服务器执行：

```bash
python scripts/smoke_test.py --base-url https://你的域名 --api-key hyk_xxx
# 可选：加一个小录音文件，验证 /v1/upload 到 OSS/S3 的链路
python scripts/smoke_test.py --base-url https://你的域名 --api-key hyk_xxx --upload-file ./sample.webm
```

这个脚本会检查 `/health`、`/ready`、`/status`、`/chat`、鉴权接口、聊天历史、可选上传，以及一次 Agent 调用。

### 数据库备份

单服务器试用部署后，可以手动备份 PostgreSQL：

```bash
python scripts/backup_postgres.py --compose-file docker-compose.prod.yml --output-dir backups
```

脚本会读取 `.env` 里的 `POSTGRES_DB` 和 `POSTGRES_USER`，通过 compose 里的 `db` 服务执行 `pg_dump`，输出到 `backups/`。

健康检查：

```bash
curl http://localhost:8000/health
curl http://localhost:8000/ready
curl http://localhost:8000/status
curl http://localhost:8000/metrics
```

`/health` 只表示进程存活；`/ready` 会检查数据库和生产关键配置。`APP_ENV=production` 时，如果缺少外部 key、仍使用默认上传签名密钥，或 `CORS_ORIGINS=*`，应用会拒绝启动。

上线前检查：

```bash
python scripts/preflight.py
```

这个脚本会检查生产必填 key、CORS、`MOCK_AI`、S3/OSS 配置、ffmpeg/ffprobe、前端自托管静态资源、Alembic 和数据库类型。服务器部署前还可以运行 `python scripts/deploy_doctor.py --env-file .env --compose-file docker-compose.prod.yml`，检查生产 env、compose 和 Docker。

## 距离真正上线还差什么

当前代码已经接近“单机 MVP 可上线试用”。还没达到严肃生产 SaaS 的部分：

- 已提供 Caddy 反向代理示例；仍需要实际云服务器、域名 DNS 和 HTTPS 连通性验证。
- ASR 上传文件已支持 `STORAGE_BACKEND=s3`；生产请配置 OSS/S3 bucket，避免多实例本地卷不一致。
- BackgroundTasks 适合 MVP；高并发或长任务建议迁到 Redis + arq/Celery。
- 当前限流是单进程内存限流；多副本部署需要网关或 Redis 统一限流。
- 还没有用户登录体系；现在是租户 API Key 模式。
- 没有计费、审计日志、速率限制、监控告警。
- 已有 Alembic 初始迁移；后续每次模型变更都要补 revision，避免生产库漂移。

## 后续待办

- [ ] 多供应商切换（pyannote 说话人分离、本地 FunASR 备选）
- [ ] arq + Redis 替换 BackgroundTasks，支持高并发
- [x] 对象存储集成（OSS/S3 兼容后端）
- [ ] 浏览器直传 multipart 上传
- [ ] 计费仪表（账单 API）
- [ ] HMAC 签名密钥按租户隔离
- [ ] 速率限制（每分钟 N 次）
- [ ] 钉钉/飞书 SDK 示例

## 鉴权方式

所有 API（除 `/`、`/health`、`/docs`）需在 Header 携带：

```
Authorization: Bearer hyk_<API_KEY>
```

API Key 格式：`hyk_` + 43 个 URL-safe Base64 字符。

## 配额

每个租户默认有 36000 秒/月（10 小时）音频转写配额。超出时返回 429。

调整配额：直接改数据库 `tenants.monthly_audio_seconds_limit` 字段。
