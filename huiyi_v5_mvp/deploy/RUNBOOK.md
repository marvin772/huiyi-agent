# Huiyi Single-Server Trial Runbook

This runbook is for a first public trial deployment on one cloud server.

## 1. Prepare DNS and server

- Point your domain, for example `api.example.com`, to the server public IP.
- Open inbound ports `80` and `443`.
- Install Docker with Compose support.

## 2. Create production env

```bash
cp deploy/production.env.example .env
python scripts/generate_secrets.py
```

Fill `.env` with real values:

- `HUIYI_DOMAIN`
- `CORS_ORIGINS=https://your-domain`
- `DASHSCOPE_API_KEY`
- `DEEPSEEK_API_KEY`
- `UPLOAD_SIGN_KEY`
- `WEBHOOK_SIGN_KEY`
- `POSTGRES_PASSWORD`
- `S3_BUCKET`
- `S3_ENDPOINT_URL`
- `S3_ACCESS_KEY_ID`
- `S3_SECRET_ACCESS_KEY`

## 3. Check before launch

```bash
python scripts/deploy_doctor.py --env-file .env --compose-file docker-compose.prod.yml
python scripts/preflight.py
```

## 4. Start

```bash
docker compose -f docker-compose.prod.yml --env-file .env up -d --build
docker compose -f docker-compose.prod.yml exec api python admin.py create-tenant "默认租户" --email you@example.com
```

## 5. Verify

```bash
python scripts/smoke_test.py --base-url https://your-domain --api-key hyk_xxx
python scripts/smoke_test.py --base-url https://your-domain --api-key hyk_xxx --upload-file ./sample.webm
```

Open `https://your-domain/chat` in the browser.

## 6. Backup

```bash
python scripts/backup_postgres.py --compose-file docker-compose.prod.yml --output-dir backups
```

Keep backup files outside the server as well.

## 7. Update

```bash
python scripts/backup_postgres.py --compose-file docker-compose.prod.yml --output-dir backups
docker compose -f docker-compose.prod.yml --env-file .env up -d --build
python scripts/smoke_test.py --base-url https://your-domain --api-key hyk_xxx
```
