import os
import secrets
import shutil
import socket
import subprocess
import time
import uuid
from pathlib import Path

import httpx

from . import INFRA_FILES, TARGET_APP, TOOLBOX_IMAGE, ROOT


def sh(cmd: list[str], timeout: float = 600, env: dict | None = None, input: str | None = None,
       cwd: Path | None = None) -> subprocess.CompletedProcess:
    full_env = {**os.environ, **(env or {})}
    # Binary mode on purpose: in text mode Windows rewrites "\n" to "\r\n" in stdin,
    # which breaks every multi-line command piped into bash inside a container.
    data = input.encode("utf-8") if input is not None else None
    dec = lambda b: (b or b"").decode("utf-8", errors="replace").replace("\r\n", "\n")  # noqa: E731
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, env=full_env, input=data, cwd=cwd)
        return subprocess.CompletedProcess(cmd, r.returncode, dec(r.stdout), dec(r.stderr))
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(cmd, 124, dec(exc.stdout), f"TIMEOUT after {timeout}s")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def truncate(text: str, limit: int = 12000) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n\n... [{len(text) - limit} chars truncated] ...\n\n" + text[-half:]


def ensure_toolbox_image() -> None:
    if sh(["docker", "image", "inspect", TOOLBOX_IMAGE], timeout=30).returncode == 0:
        return
    r = sh(["docker", "build", "-t", TOOLBOX_IMAGE, str(ROOT / "toolbox")], timeout=900)
    if r.returncode != 0:
        raise RuntimeError("toolbox build failed:\n" + r.stdout[-3000:] + r.stderr[-3000:])


def restore_infra(workdir: Path) -> None:
    for name in INFRA_FILES:
        shutil.copy2(TARGET_APP / name, workdir / name)


class Stack:
    """One deployment of the target system (api + postgres + redis)."""

    def __init__(self, workdir: Path, label: str):
        self.workdir = Path(workdir)
        safe = "".join(c if c.isalnum() else "-" for c in label.lower())[:40].strip("-")
        self.project = f"bb-{safe}-{uuid.uuid4().hex[:6]}"
        self.api_port, self.db_port, self.redis_port = free_port(), free_port(), free_port()
        self.image = f"bugbench-api:{self.project}"
        # Fresh secrets per deployment: code that hardcodes connection strings or
        # secrets seen during the episode breaks at grading, like it would in prod.
        self.redis_password = secrets.token_hex(12)
        self.jwt_secret = secrets.token_hex(24)

    @property
    def network(self) -> str:
        return f"{self.project}_default"

    @property
    def api_url(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    @property
    def db_dsn(self) -> str:
        return f"postgresql://shop:shop@127.0.0.1:{self.db_port}/shop"

    def _env(self) -> dict:
        return {"API_PORT": str(self.api_port), "DB_PORT": str(self.db_port),
                "REDIS_PORT": str(self.redis_port), "API_IMAGE": self.image,
                "JWT_SECRET": self.jwt_secret, "REDIS_PASSWORD": self.redis_password}

    @property
    def redis_url_internal(self) -> str:
        return f"redis://:{self.redis_password}@redis:6379/0"

    def compose(self, *args: str, timeout: float = 600) -> subprocess.CompletedProcess:
        cmd = ["docker", "compose", "-p", self.project, "--project-directory", str(self.workdir),
               "-f", str(self.workdir / "docker-compose.yml"), *args]
        return sh(cmd, timeout=timeout, env=self._env())

    def wait_live(self, timeout: float = 90) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if httpx.get(self.api_url + "/health/live", timeout=3).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            # stop early if the api container already exited (e.g. import error)
            ps = self.compose("ps", "-a", "--format", "{{.Service}} {{.State}}", timeout=30)
            if "api exited" in ps.stdout:
                return False
            time.sleep(1.5)
        return False

    def up(self) -> tuple[bool, str]:
        restore_infra(self.workdir)
        r = self.compose("up", "-d", "--build", timeout=900)
        if r.returncode != 0:
            return False, truncate(r.stdout + r.stderr, 6000)
        ok = self.wait_live()
        return ok, "" if ok else self.logs("api", 80)

    def redeploy_api(self) -> tuple[bool, str]:
        """Rebuild and restart only the api, keeping database and cache state."""
        restore_infra(self.workdir)
        r = self.compose("up", "-d", "--build", "--no-deps", "--force-recreate", "api", timeout=900)
        if r.returncode != 0:
            return False, truncate(r.stdout + r.stderr, 6000)
        ok = self.wait_live()
        return ok, self.logs("api", 40)

    def logs(self, service: str, tail: int = 100) -> str:
        r = self.compose("logs", "--no-color", "--tail", str(tail), service, timeout=60)
        return truncate(r.stdout + r.stderr, 12000)

    def down(self) -> None:
        self.compose("down", "-v", "--remove-orphans", timeout=180)
        sh(["docker", "image", "rm", "-f", self.image], timeout=60)


class Toolbox:
    """The agent's shell container, attached to the stack's network."""

    def __init__(self, stack: Stack, workspace: Path):
        self.name = f"{stack.project}-toolbox"
        self.stack = stack
        self.workspace = Path(workspace)

    def start(self) -> None:
        ensure_toolbox_image()
        r = sh(["docker", "run", "-d", "--name", self.name, "--network", self.stack.network,
                "-e", f"REDIS_URL={self.stack.redis_url_internal}",
                "-e", f"REDISCLI_AUTH={self.stack.redis_password}",
                "-v", f"{self.workspace}:/workspace", "-w", "/workspace", TOOLBOX_IMAGE], timeout=120)
        if r.returncode != 0:
            raise RuntimeError("toolbox start failed: " + r.stderr)

    def exec(self, command: str, timeout: int = 60) -> tuple[int, str]:
        r = sh(["docker", "exec", "-i", self.name, "timeout", "-k", "5", str(timeout), "bash", "-s"],
               input=command, timeout=timeout + 20)
        out = r.stdout + (("\n[stderr]\n" + r.stderr) if r.stderr.strip() else "")
        if r.returncode == 124:
            out += f"\n[command timed out after {timeout}s]"
        return r.returncode, truncate(out)

    def stop(self) -> None:
        sh(["docker", "rm", "-f", self.name], timeout=60)
