"""Supervise the desktop processes as the unprivileged container user."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def main():
    if not os.environ.get("VGA_DRIVER_TOKEN") or not os.environ.get("VGA_VNC_PASSWORD"):
        raise SystemExit("Both VGA_DRIVER_TOKEN and VGA_VNC_PASSWORD must be configured")
    processes = []
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    def launch(args):
        process = subprocess.Popen(args)
        processes.append(process)
        return process

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    Path("/home/gamer/.Xauthority").touch()
    password_file = "/home/gamer/.vnc-password"
    subprocess.run(["x11vnc", "-storepasswd", os.environ["VGA_VNC_PASSWORD"], password_file], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os.chmod(password_file, 0o600)
    try:
        launch(["Xvfb", ":99", "-screen", "0", "1280x800x24", "-ac", "-nolisten", "tcp"])
        deadline = time.monotonic() + 15
        while not Path("/tmp/.X11-unix/X99").exists():
            if time.monotonic() > deadline:
                raise RuntimeError("Xvfb failed to start")
            time.sleep(0.1)
        launch(["openbox"])
        launch([
            "chromium", "--no-sandbox", "--disable-dev-shm-usage", "--no-first-run",
            "--no-default-browser-check", "--password-store=basic", "--disable-features=Translate",
            "--remote-debugging-address=127.0.0.1", "--remote-debugging-port=9222",
            "--remote-allow-origins=*", "--user-data-dir=/home/gamer/.config/chromium",
            "--kiosk", "about:blank",
        ])
        launch(["x11vnc", "-display", ":99", "-rfbport", "5900", "-localhost", "-rfbauth", password_file, "-forever", "-shared", "-noxdamage", "-quiet"])
        launch(["websockify", "--web=/usr/share/novnc", "6080", "127.0.0.1:5900"])
        launch([sys.executable, "-m", "uvicorn", "driver.app:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"])
        while not stopping:
            for process in processes:
                if process.poll() is not None:
                    raise RuntimeError(f"Desktop process exited with code {process.returncode}")
            time.sleep(0.3)
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    main()
