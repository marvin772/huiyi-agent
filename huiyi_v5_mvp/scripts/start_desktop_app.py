"""Start Huiyi as a local desktop-style app.

This starts the FastAPI backend and opens Huiyi in the default browser.
For real recording/ASR it prefers a fixed public URL or OSS/S3 storage.
Temporary localtunnel is disabled unless HUIYI_ENABLE_TUNNEL=true.
"""
from __future__ import annotations

import os
import re
import signal
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass


def start_process(args: list[str]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        args,
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )


def free_port_8000() -> None:
    """启动前先释放 8000 端口：结束占用它的旧进程（多为上一次没关干净的会意后端）。
    这样双击启动 = 干净重启 + 加载最新代码，不再出现 Errno 48 address already in use。"""
    try:
        out = subprocess.run(["lsof", "-ti", "tcp:8000"], capture_output=True, text=True, timeout=5)
    except FileNotFoundError:
        return  # 没有 lsof（极少见），交给后续 bind 报错
    except Exception:
        return
    pids = [p.strip() for p in out.stdout.split() if p.strip().isdigit()]
    if not pids:
        return
    for pid in pids:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except Exception:
            pass
    time.sleep(1.5)
    try:
        out2 = subprocess.run(["lsof", "-ti", "tcp:8000"], capture_output=True, text=True, timeout=5)
        for pid in (p.strip() for p in out2.stdout.split() if p.strip().isdigit()):
            try:
                os.kill(int(pid), signal.SIGKILL)  # 还没退就强制结束
            except Exception:
                pass
    except Exception:
        pass
    print(f"已释放端口 8000（结束旧进程 {', '.join(pids)}），准备重新启动…")


def backend_is_running() -> bool:
    try:
        with urllib.request.urlopen("http://localhost:8000/status", timeout=2) as resp:
            return resp.status == 200 and b"Huiyi AI API" in resp.read(300)
    except Exception:
        return False


def get_status() -> dict:
    try:
        with urllib.request.urlopen("http://localhost:8000/status", timeout=2) as resp:
            if resp.status == 200:
                import json
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        pass
    return {}


def storage_is_public(status: dict) -> bool:
    storage = status.get("storage") or {}
    return storage.get("backend") == "s3" and storage.get("s3_bucket") == "configured"


def open_huiyi(url: str) -> None:
    if os.getenv("HUIYI_NO_BROWSER", "").lower() in {"1", "true", "yes"}:
        print(f"浏览器打开已跳过：{url}")
        return
    webbrowser.open(url)


def main() -> int:
    print("会意正在启动...")
    fixed_public_url = os.getenv("HUIYI_PUBLIC_URL", "").strip().rstrip("/")
    if fixed_public_url:
        print(f"检测到固定公网地址：{fixed_public_url}/chat")
        open_huiyi(fixed_public_url + "/chat")
        return 0

    # 先释放 8000 端口（结束上次没关干净的旧后端），再启动全新进程 —— 保证加载最新代码、不撞端口
    free_port_8000()
    backend: subprocess.Popen[str] | None = start_process(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", "8000"]
    )
    tunnel: subprocess.Popen[str] | None = None

    def cleanup(*_):
      print("\n正在关闭会意...")
      if tunnel and tunnel.poll() is None:
          tunnel.terminate()
      if backend and backend.poll() is None:
          backend.terminate()
      raise SystemExit(0)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    if backend:
        time.sleep(2)
    if backend and backend.poll() is not None:
        print("后端启动失败：")
        if backend.stdout:
            print(backend.stdout.read())
        return 1

    print("后端已启动：http://localhost:8000/chat")
    status = get_status()
    if storage_is_public(status):
        print("检测到 OSS/S3 对象存储已配置：录音文件会上传到公网存储。")
        print("无需临时公网通道，直接打开本地会意。")
        open_huiyi("http://localhost:8000/chat")
        print("\n保持这个窗口打开。关闭窗口或按 Ctrl+C 会停止会意。")
        while True:
            if backend and backend.poll() is not None:
                print("后端已退出。")
                return backend.returncode or 0
            time.sleep(2)

    if os.getenv("HUIYI_ENABLE_TUNNEL", "").lower() not in {"1", "true", "yes"}:
        print("未启用临时公网通道。请配置 OSS/S3 后使用真实录音转写。")
        open_huiyi("http://localhost:8000/chat")
        print("\n保持这个窗口打开。关闭窗口或按 Ctrl+C 会停止会意。")
        while True:
            if backend and backend.poll() is not None:
                print("后端已退出。")
                return backend.returncode or 0
            time.sleep(2)

    npx = shutil.which("npx")
    if not npx:
        print("没有找到 npx，先打开本地版。录音公网通道不可用。")
        open_huiyi("http://localhost:8000/chat")
        return 0

    print("正在启动公网录音通道 localtunnel...")
    tunnel = start_process([npx, "--yes", "localtunnel", "--port", "8000"])

    tunnel_url = ""
    if tunnel.stdout:
        for line in tunnel.stdout:
            print(line.rstrip())
            match = re.search(r"https://[\w.-]+\.loca\.lt", line)
            if match:
                tunnel_url = match.group(0)
                break

    if tunnel_url:
        app_url = tunnel_url.rstrip("/") + "/chat"
        print(f"\n会意已就绪：{app_url}")
        print("如果 localtunnel 出现安全确认页，输入页面上显示的 IP 后继续。")
        open_huiyi(app_url)
    else:
        print("\n没有拿到 localtunnel 地址，先打开本地版。录音转写需要公网地址。")
        open_huiyi("http://localhost:8000/chat")

    print("\n保持这个窗口打开。关闭窗口或按 Ctrl+C 会停止会意。")
    while True:
        if backend and backend.poll() is not None:
            print("后端已退出。")
            return backend.returncode or 0
        if tunnel and tunnel.poll() is not None:
            print("localtunnel 已退出。录音转写可能不可用。")
            return tunnel.returncode or 0
        time.sleep(2)


if __name__ == "__main__":
    raise SystemExit(main())
