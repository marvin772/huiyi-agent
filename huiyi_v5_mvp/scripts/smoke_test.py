"""Production smoke test for a deployed Huiyi API."""
import argparse
import sys
from pathlib import Path

import httpx


def fail(message: str) -> None:
    raise RuntimeError(message)


def ok(message: str) -> None:
    print(f"OK  {message}")


def request(client: httpx.Client, method: str, path: str, **kwargs) -> httpx.Response:
    response = client.request(method, path, **kwargs)
    if response.status_code >= 400:
        fail(f"{method} {path} -> {response.status_code}: {response.text[:300]}")
    return response


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke test Huiyi after deployment")
    parser.add_argument("--base-url", required=True, help="Example: https://api.example.com")
    parser.add_argument("--api-key", required=True, help="hyk_... tenant API key")
    parser.add_argument("--upload-file", help="Optional small audio file to test /v1/upload")
    parser.add_argument("--agent-text", default="请回复：会意 smoke test OK", help="Short text for /v1/agent/chat")
    args = parser.parse_args()

    headers = {"Authorization": f"Bearer {args.api_key}"}
    base_url = args.base_url.rstrip("/")

    with httpx.Client(base_url=base_url, timeout=30.0, follow_redirects=True) as client:
        request(client, "GET", "/health")
        ok("/health")

        ready = request(client, "GET", "/ready").json()
        if ready.get("status") != "ready":
            fail(f"/ready returned {ready}")
        ok("/ready")

        status = request(client, "GET", "/status").json()
        if status.get("environment") != "production":
            fail(f"expected production environment, got {status.get('environment')}")
        if status.get("mock_ai"):
            fail("MOCK_AI must be false in production")
        ok("/status production")

        request(client, "GET", "/chat")
        ok("/chat")

        request(client, "GET", "/v1/meetings", headers=headers)
        ok("authenticated /v1/meetings")

        session = request(
            client,
            "POST",
            "/v1/chat/sessions",
            headers=headers,
            json={"title": "Smoke Test"},
        ).json()
        session_id = session.get("id")
        if not session_id:
            fail(f"chat session id missing: {session}")
        ok("chat session create")

        request(
            client,
            "POST",
            f"/v1/chat/sessions/{session_id}/messages",
            headers=headers,
            json={"role": "user", "content": "smoke test"},
        )
        ok("chat message persist")

        if args.upload_file:
            upload_path = Path(args.upload_file)
            if not upload_path.exists():
                fail(f"upload file not found: {upload_path}")
            with upload_path.open("rb") as f:
                upload = request(
                    client,
                    "POST",
                    "/v1/upload",
                    headers=headers,
                    data={"title": "Smoke Upload", "scenario": "meeting"},
                    files={"file": (upload_path.name, f, "audio/webm")},
                ).json()
            if not upload.get("audio_url"):
                fail(f"upload audio_url missing: {upload}")
            ok("/v1/upload")

        agent = request(
            client,
            "POST",
            "/v1/agent/chat",
            headers=headers,
            json={"message": args.agent_text, "scenario": "meeting"},
        ).json()
        if not agent.get("reply"):
            fail(f"agent reply missing: {agent}")
        ok("/v1/agent/chat")

    print("\nSmoke test passed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        sys.exit(1)
