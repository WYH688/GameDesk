"""Docker CLI lifecycle for isolated, labelled Linux game desktops."""

import json
import hashlib
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx


MANAGED_LABEL = "io.virtual-game-agent.managed"
PROJECT_LABEL = "io.virtual-game-agent.project"
SESSION_LABEL = "io.virtual-game-agent.session"


class RuntimeUnavailable(RuntimeError):
    pass


class DockerRuntime:
    def __init__(self, project_root, image="virtual-game-agent:local"):
        self.project_root = Path(project_root).resolve()
        self.image = image
        self.project_id = hashlib.sha256(str(self.project_root).casefold().encode()).hexdigest()[:24]

    def _command(self, args, timeout=30):
        try:
            result = subprocess.run(
                ["docker", *args], cwd=self.project_root, capture_output=True,
                text=True, encoding="utf-8", errors="replace", timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError:
            raise RuntimeUnavailable("Docker CLI is unavailable. Install Docker Desktop.") from None
        except subprocess.TimeoutExpired:
            raise RuntimeUnavailable(f"Docker {args[0]} timed out after {timeout} seconds.") from None
        if result.returncode:
            detail = result.stderr.strip() or result.stdout.strip()
            detail = re.sub(r"(VGA_DRIVER_TOKEN|VGA_VNC_PASSWORD)=\S+", r"\1=[redacted]", detail)
            raise RuntimeUnavailable(f"Docker {args[0]} failed: {detail[-2000:]}")
        return result.stdout.strip()

    def doctor(self):
        status = {"available": False, "image": self.image, "image_ready": False}
        if not shutil.which("docker"):
            status["error"] = "Docker CLI is unavailable. Install and start Docker Desktop."
            return status
        try:
            status["server_version"] = self._command(["info", "--format", "{{.ServerVersion}}"], timeout=8)
            status["available"] = True
            self._command(["image", "inspect", self.image], timeout=8)
            status["image_ready"] = True
        except RuntimeUnavailable as exc:
            status["error"] = str(exc)
        return status

    def build(self):
        output = self._command(["build", "--tag", self.image, "."], timeout=1800)
        return {"image": self.image, "output": output[-4000:]}

    def create(self, session_id):
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session_id):
            raise ValueError("Invalid session ID")
        token = secrets.token_urlsafe(32)
        vnc_password = secrets.token_hex(4)
        container_id = self._command([
            "run", "--detach", "--init",
            "--name", f"vga-{session_id}",
            "--label", f"{MANAGED_LABEL}=true",
            "--label", f"{SESSION_LABEL}={session_id}",
            "--label", f"{PROJECT_LABEL}={self.project_id}",
            "--cpus", "2", "--memory", "2g", "--shm-size", "512m",
            "--pids-limit", "512", "--security-opt", "no-new-privileges:true",
            "--publish", "127.0.0.1::8000", "--publish", "127.0.0.1::6080",
            "--add-host", "host.docker.internal:host-gateway",
            "--env", f"VGA_DRIVER_TOKEN={token}",
            "--env", f"VGA_VNC_PASSWORD={vnc_password}",
            self.image,
        ])
        handle = {"container_id": container_id, "session_id": session_id, "token": token}
        try:
            inspection = json.loads(self._command(["inspect", container_id]))[0]
            ports = inspection["NetworkSettings"]["Ports"]
            api_port = self._loopback_port(ports, "8000/tcp")
            viewer_port = self._loopback_port(ports, "6080/tcp")
            query = urlencode({"autoconnect": "1", "resize": "scale", "view_only": "1", "password": vnc_password})
            handle.update({
                "api_url": f"http://127.0.0.1:{api_port}",
                "viewer_url": f"http://127.0.0.1:{viewer_port}/vnc.html?{query}",
            })
            self._wait_ready(handle)
            return handle
        except Exception:
            try:
                self.destroy(handle)
            except Exception:
                pass
            raise

    def recover(self, session_id):
        """Recover only the exact saved session, including legacy labelled desktops."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", session_id):
            raise ValueError("Invalid session ID")
        output = self._command([
            "ps", "--all", "--filter", f"label={MANAGED_LABEL}=true",
            "--filter", f"label={SESSION_LABEL}={session_id}", "--format", "{{.ID}}",
        ])
        candidates = output.splitlines()
        if not candidates:
            return None
        if len(candidates) != 1:
            raise RuntimeUnavailable("Multiple containers claim this saved session")
        container_id = candidates[0]
        inspection = json.loads(self._command(["inspect", container_id]))[0]
        labels = inspection.get("Config", {}).get("Labels") or {}
        if labels.get(MANAGED_LABEL) != "true" or labels.get(SESSION_LABEL) != session_id:
            raise RuntimeUnavailable("Saved desktop labels do not match its session")
        if labels.get(PROJECT_LABEL, self.project_id) != self.project_id:
            raise RuntimeUnavailable("Saved desktop belongs to a different project")
        if not inspection.get("State", {}).get("Running"):
            return {"container_id": container_id, "session_id": session_id, "running": False}
        environment = dict(item.split("=", 1) for item in inspection.get("Config", {}).get("Env", []) if "=" in item)
        token = environment.get("VGA_DRIVER_TOKEN")
        password = environment.get("VGA_VNC_PASSWORD")
        if not token or not password:
            raise RuntimeUnavailable("Saved desktop has no authentication configuration")
        ports = inspection["NetworkSettings"]["Ports"]
        api_port = self._loopback_port(ports, "8000/tcp")
        viewer_port = self._loopback_port(ports, "6080/tcp")
        query = urlencode({"autoconnect": "1", "resize": "scale", "view_only": "1", "password": password})
        return {
            "container_id": container_id, "session_id": session_id, "token": token,
            "api_url": f"http://127.0.0.1:{api_port}",
            "viewer_url": f"http://127.0.0.1:{viewer_port}/vnc.html?{query}",
            "running": bool(inspection.get("State", {}).get("Running")),
        }

    @staticmethod
    def _loopback_port(ports, name):
        mappings = ports.get(name) or []
        if len(mappings) != 1 or mappings[0].get("HostIp") != "127.0.0.1":
            raise RuntimeUnavailable("Desktop ports must be bound to 127.0.0.1")
        return int(mappings[0]["HostPort"])

    def _wait_ready(self, handle):
        deadline = time.monotonic() + 90
        with httpx.Client(timeout=3, trust_env=False) as client:
            while time.monotonic() < deadline:
                try:
                    response = client.get(handle["api_url"] + "/health", headers={"Authorization": f"Bearer {handle['token']}"})
                    if response.status_code == 200 and response.json().get("ready"):
                        return
                except (httpx.HTTPError, ValueError):
                    pass
                time.sleep(0.5)
        raise RuntimeUnavailable("Virtual desktop did not become ready within 90 seconds. Inspect its Docker logs.")

    def destroy(self, handle):
        container_id = handle["container_id"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", container_id):
            raise ValueError("Invalid container ID")
        inspection = json.loads(self._command(["inspect", container_id]))[0]
        labels = inspection.get("Config", {}).get("Labels") or {}
        if labels.get(MANAGED_LABEL) != "true":
            raise RuntimeUnavailable("Refusing to remove a container without the managed label")
        if labels.get(PROJECT_LABEL, self.project_id) != self.project_id:
            raise RuntimeUnavailable("Refusing to remove another project's desktop")
        if handle.get("session_id") and labels.get(SESSION_LABEL) != handle["session_id"]:
            raise RuntimeUnavailable("Refusing to remove a different session's desktop")
        self._command(["rm", "--force", container_id])

    def list_managed(self):
        output = self._command([
            "ps", "--all", "--filter", f"label={MANAGED_LABEL}=true",
            "--format", "{{json .}}",
        ])
        return [json.loads(line) for line in output.splitlines() if line.strip()]
