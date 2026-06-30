"""Create a PostgreSQL backup from the Docker Compose db service."""
import argparse
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path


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


def main() -> int:
    parser = argparse.ArgumentParser(description="Back up Huiyi PostgreSQL via docker compose pg_dump")
    parser.add_argument("--compose-file", default="docker-compose.prod.yml")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--output-dir", default="backups")
    parser.add_argument("--db-service", default="db")
    args = parser.parse_args()

    env_values = load_env(Path(args.env_file))
    db_name = env_values.get("POSTGRES_DB") or os.getenv("POSTGRES_DB") or "huiyi_v5"
    db_user = env_values.get("POSTGRES_USER") or os.getenv("POSTGRES_USER") or "huiyi"

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = output_dir / f"huiyi_{db_name}_{stamp}.sql"

    cmd = [
        "docker", "compose", "-f", args.compose_file,
        "exec", "-T", args.db_service,
        "pg_dump", "-U", db_user, db_name,
    ]
    try:
        with output_path.open("wb") as f:
            proc = subprocess.run(cmd, stdout=f, stderr=subprocess.PIPE, check=False)
    except FileNotFoundError:
        print("FAIL docker command not found", file=sys.stderr)
        return 1

    if proc.returncode != 0:
        output_path.unlink(missing_ok=True)
        print(proc.stderr.decode(errors="replace")[-1000:], file=sys.stderr)
        return proc.returncode

    print(output_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
