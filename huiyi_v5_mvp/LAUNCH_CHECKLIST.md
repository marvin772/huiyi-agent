# 会意上线前改进清单

## 已完成到可内测

- Web 端三栏工作台：历史记录、Agent 对话、总知识库。
- 本地演示模式状态提示：顶部显示“演示模式 / 正式模式 / 未配置模型”。
- Agent SSE 进度流、长音频切片、多 URL ASR 拼接。
- API Key 鉴权、租户隔离、基础限流、生产启动配置检查。
- Dockerfile、docker-compose、PostgreSQL 配置、`/health`、`/ready`、`/status`。
- PWA 基础资源和 service worker 缓存版本管理。
- 前端依赖已改为 `/static/vendor/` 自托管，不再依赖 CDN。
- `python scripts/preflight.py` 上线前检查脚本。
- Alembic 初始迁移和 docker-compose 启动前自动 `alembic upgrade head`。
- 上传文件支持 `STORAGE_BACKEND=s3` 的 OSS/S3 兼容对象存储。
- `deploy/Caddyfile.example` HTTPS 反向代理示例。
- `deploy/production.env.example` 生产环境变量模板。
- `docker-compose.prod.yml` 单服务器 HTTPS 试用部署配置。
- `scripts/generate_secrets.py` 生产随机密钥生成脚本。
- `scripts/backup_postgres.py` PostgreSQL 手动备份脚本。
- `scripts/smoke_test.py` 部署后冒烟测试脚本。
- `scripts/deploy_doctor.py` 单服务器部署前总检查脚本。
- `deploy/RUNBOOK.md` 单服务器试用部署手册。
- 自动加载 `.env`，本地启动不再必须传 `uvicorn --env-file`。
- `/metrics` Prometheus 风格基础监控指标。

## 正式网页端上线还需要

- 真实 `DASHSCOPE_API_KEY`、`DEEPSEEK_API_KEY`、随机 `UPLOAD_SIGN_KEY`、`WEBHOOK_SIGN_KEY`。
- 云服务器或容器平台、域名、HTTPS、反向代理；可从 `deploy/Caddyfile.example` 起步。
- PostgreSQL 持久化数据库和备份策略；试用阶段可用 `scripts/backup_postgres.py` 手动备份。
- 首次部署前执行 `alembic upgrade head`；compose 已自动执行，非 compose 部署需手动纳入发布流程。
- 配置 OSS/S3：`STORAGE_BACKEND=s3`、bucket、access key、secret key、endpoint，并用 `scripts/smoke_test.py --upload-file` 确认预签名 URL 链路。
- Redis 队列替换 FastAPI BackgroundTasks，承接长 ASR/总结任务。
- 部署前执行 `python scripts/deploy_doctor.py --env-file .env --compose-file docker-compose.prod.yml`。
- 部署后执行 `python scripts/smoke_test.py --base-url https://你的域名 --api-key hyk_xxx`。
- 监控告警接入：将 `/metrics` 接到 Prometheus/Grafana 或云监控，并配置告警规则。

## App 化还需要

- PWA 安装体验打磨：启动图、离线提示、版本更新提示。
- 移动端录音权限和后台中断恢复测试。
- 若走 iOS/Android 壳：Capacitor 打包、权限声明、应用图标、隐私政策链接。

## 暂不做但上线后必须排期

- 用户账号体系和团队协作权限。
- 账单、用量明细、套餐限制。
- 数据库迁移后续版本管理规范：每次模型变更都补一条 Alembic revision。
- 审计日志和数据导出/删除合规流程。
