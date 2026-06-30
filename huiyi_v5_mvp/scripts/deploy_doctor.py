"""Deployment readiness doctor for Huiyi single-server production setup."""
import argparse
import shutil
import subprocess
import sys
from pathlib import Path

PLACEHOLDER_HINTS = (
    "replace-me",
    "replace-with",
    "api.example.com",
    "sk-xxxxxxxx",
    "<",
    ">",
)
REQUIRED_ENV = (
    "HUIYI_DOMAIN",
    "APP_ENV",
    "MOCK_AI",
    "AUTO_CREATE_TABLES",
    "DASHSCOPE_API_KEY",
    "DEEPSEEK_API_KEY",
    "UPLOAD_SIGN_KEY",
    "WEBHOOK_SIGN_KEY",
    "CORS_ORIGINS",
    "POSTGRES_PASSWORD",
    "STORAGE_BACKEND",
    "S3_BUCKET",
    "S3_ACCESS_KEY_ID",
    "S3_SECRET_ACCESS_KEY",
)


def load_env(path: Path) -> dict[str, str]:
    values = {}
    if not path.exists():
        return values
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def ok(message: str) -> None:
    print(f"OK   {message}")


def warn(message: str) -> None:
    print(f"WARN {message}")


def fail(message: str) -> None:
    print(f"FAIL {message}")


def has_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(hint in lowered for hint in PLACEHOLDER_HINTS)


def run_quiet(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description="Check Huiyi production deployment files before launch")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--compose-file", default="docker-compose.prod.yml")
    parser.add_argument("--skip-docker", action="store_true", help="Skip docker compose config check")
    args = parser.parse_args()

    failed = 0
    env_path = Path(args.env_file)
    compose_path = Path(args.compose_file)

    env_values = load_env(env_path)
    if env_path.exists():
        ok(f"{env_path} exists")
    else:
        fail(f"{env_path} missing")
        failed += 1

    for name in REQUIRED_ENV:
        value = env_values.get(name, "")
        if not value:
            fail(f"{name} missing")
            failed += 1
        elif has_placeholder(value):
            fail(f"{name} still looks like a placeholder")
            failed += 1
        else:
            ok(name)

    if env_values.get("APP_ENV") != "production":
        fail("APP_ENV must be production")
        failed += 1
    if env_values.get("MOCK_AI", "").lower() == "true":
        fail("MOCK_AI must be false")
        failed += 1
    if env_values.get("AUTO_CREATE_TABLES", "").lower() == "true":
        fail("AUTO_CREATE_TABLES must be false; use Alembic migrations")
        failed += 1
    if env_values.get("STORAGE_BACKEND") != "s3":
        fail("STORAGE_BACKEND must be s3 in production")
        failed += 1

    cors = env_values.get("CORS_ORIGINS", "")
    domain = env_values.get("HUIYI_DOMAIN", "")
    if domain and cors and domain not in cors:
        warn("HUIYI_DOMAIN is not present in CORS_ORIGINS; browser calls may fail")

    for rel in [
        "Dockerfile",
        "alembic.ini",
        "alembic/env.py",
        "deploy/Caddyfile.docker",
        "scripts/preflight.py",
        "scripts/smoke_test.py",
        "scripts/backup_postgres.py",
    ]:
        if Path(rel).exists():
            ok(rel)
        else:
            fail(f"{rel} missing")
            failed += 1

    if compose_path.exists():
        ok(f"{compose_path} exists")
    else:
        fail(f"{compose_path} missing")
        failed += 1

    docker = shutil.which("docker")
    if args.skip_docker:
        warn("docker checks skipped")
    elif not docker:
        fail("docker command not found")
        failed += 1
    else:
        ok("docker command")
        proc = run_quiet([docker, "compose", "-f", str(compose_path), "--env-file", str(env_path), "config"])
        if proc.returncode == 0:
            ok("docker compose config")
        else:
            fail("docker compose config failed")
            print((proc.stderr or proc.stdout)[-1200:])
            failed += 1

    if failed:
        print(f"\n{failed} blocking issue(s). Fix them before launch.")
        return 1

    print("\nDeployment doctor passed.")
    print("Next:")
    print(f"  docker compose -f {compose_path} --env-file {env_path} up -d --build")
    print("  docker compose -f docker-compose.prod.yml exec api python admin.py create-tenant '默认租户' --email you@example.com")
    print("  python scripts/smoke_test.py --base-url https://$HUIYI_DOMAIN --api-key hyk_xxx")
    return 0


if __name__ == "__main__":
    sys.exit(main())
