"""Generate production secrets for Huiyi .env."""
import secrets


def token() -> str:
    return secrets.token_urlsafe(48)


if __name__ == "__main__":
    print(f"UPLOAD_SIGN_KEY={token()}")
    print(f"WEBHOOK_SIGN_KEY={token()}")
    print(f"POSTGRES_PASSWORD={token()}")
