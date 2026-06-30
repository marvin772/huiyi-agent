"""会意桌面 App 壳。

双击 会意.app（或运行本脚本）后：
1. 启动 FastAPI 后端（如果还没在跑）
2. 用 Chrome/Edge/Brave 的 App 模式打开一个独立应用窗口（无地址栏、无标签页）
3. 守护窗口进程：关闭窗口 = 自动停止后端，不留后台进程

找不到 Chromium 系浏览器时回退到系统默认浏览器（此时关闭页面不会停后端，
需要手动退出，行为与旧版 start_desktop_app.py 一致）。

可调环境变量：
  HUIYI_PORT           后端端口，默认 8000
  HUIYI_SHELL_BROWSER  浏览器可执行文件路径（优先于自动探测，便于测试/自定义）
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORT = os.environ.get("HUIYI_PORT", "8000").strip() or "8000"
BASE_URL = f"http://localhost:{PORT}"
APP_URL = f"{BASE_URL}/chat"
STATUS_URL = f"{BASE_URL}/status"
PROFILE_DIR = ROOT / ".huiyi_shell_profile"

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

MAC_BROWSERS = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
]


def log(msg: str) -> None:
    print(f"[会意] {msg}", flush=True)


def backend_is_running() -> bool:
    try:
        with urllib.request.urlopen(STATUS_URL, timeout=2) as resp:
            return resp.status == 200 and b"Huiyi AI API" in resp.read(300)
    except Exception:
        return False


def start_backend() -> subprocess.Popen | None:
    """启动后端；如果已有实例在跑则复用并返回 None。"""
    if backend_is_running():
        log(f"检测到后端已在 {BASE_URL} 运行，直接复用（退出时不会停止它）。")
        return None
    log("正在启动后端…")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", PORT],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )
    deadline = time.time() + 40
    while time.time() < deadline:
        if proc.poll() is not None:
            if port_in_use():
                log(f"后端启动失败：端口 {PORT} 已被其他程序占用。")
                log(f"解决：退出占用程序，或设置环境变量 HUIYI_PORT 换一个端口后重开会意。")
            else:
                log("后端启动失败，请用 启动会意.command 查看具体报错。")
            raise SystemExit(1)
        if backend_is_running():
            log(f"后端就绪：{BASE_URL}")
            return proc
        time.sleep(0.5)
    proc.terminate()
    log("后端 40 秒内没有就绪，已停止。请检查端口占用或配置。")
    raise SystemExit(1)


def port_in_use() -> bool:
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            return s.connect_ex(("127.0.0.1", int(PORT))) == 0
    except Exception:
        return False


def other_windows_open() -> bool:
    """是否还有其他会意应用窗口在用同一个浏览器配置目录。"""
    try:
        res = subprocess.run(
            ["pgrep", "-f", str(PROFILE_DIR)],
            capture_output=True, timeout=5,
        )
        return res.returncode == 0
    except Exception:
        return False


def find_browser() -> str | None:
    custom = os.environ.get("HUIYI_SHELL_BROWSER", "").strip()
    if custom:
        return custom if Path(custom).exists() else None
    for path in MAC_BROWSERS:
        if Path(path).exists():
            return path
    return None


def open_app_window(browser: str) -> subprocess.Popen:
    PROFILE_DIR.mkdir(exist_ok=True)
    return subprocess.Popen(
        [
            browser,
            f"--app={APP_URL}",
            f"--user-data-dir={PROFILE_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=TranslateUI",
            "--window-size=1380,900",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def stop(proc: subprocess.Popen | None, name: str, timeout: float = 8.0) -> None:
    if proc is None or proc.poll() is not None:
        return
    log(f"正在停止{name}…")
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()


def main() -> int:
    backend = None
    window = None

    def handle_signal(_sig, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, handle_signal)

    try:
        backend = start_backend()
        browser = find_browser()
        if browser:
            log("正在打开会意应用窗口（关闭窗口即退出会意）…")
            window = open_app_window(browser)
            window.wait()
            log("应用窗口已关闭。")
            # 录音保护：如果还有其他会意窗口（同一配置目录）开着，
            # 等它们全部关闭后再停后端，避免打断正在进行的录音/转写。
            if backend is not None and other_windows_open():
                log("检测到其他会意窗口仍在使用，等待全部关闭后再停止服务…")
                while other_windows_open():
                    time.sleep(2)
                log("所有会意窗口已关闭。")
        else:
            log("没有找到 Chrome/Edge/Brave，改用系统默认浏览器打开。")
            log("注意：这种方式下关闭网页不会停止后端，需要手动退出本程序。")
            webbrowser.open(APP_URL)
            while True:
                if backend is not None and backend.poll() is not None:
                    log("后端已退出。")
                    return backend.returncode or 0
                time.sleep(2)
    except KeyboardInterrupt:
        log("收到退出信号。")
    finally:
        stop(window, "应用窗口", timeout=4)
        stop(backend, "后端")
        log("会意已退出。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
