"""The episode environment an agent interacts with.

reset() deploys the buggy system and returns the task prompt; step() executes
one tool call against the live system. The agent sees the whole running stack
(HTTP API, Postgres, Redis, container logs) but never the hidden tests.
"""
import difflib
import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .docker_utils import Stack, Toolbox, truncate
from .tasks import Task, materialize

SYSTEM_PROMPT = """\
You are an on-call backend engineer. You have shell access to a production-like
deployment of ShopAPI, a FastAPI service backed by PostgreSQL and Redis,
running under docker compose. An issue has been reported against it. Find the
root cause and fix it in the application code.

Environment
- Your shell runs in a container on the same network as the service.
  The source code is mounted at /workspace (application code lives in /workspace/app).
- The live API is at $API_URL (http://api:8000). OpenAPI docs: $API_URL/openapi.json.
- Postgres: `psql` works with no arguments (PGHOST/PGUSER/PGPASSWORD/PGDATABASE are set).
- Redis: `redis-cli -h redis` (auth is preset; the full URL is in $REDIS_URL).
- The API runs as 2 uvicorn worker processes.
- An admin account exists: username `admin`, password `admin-pass-123`.
- Use the service_logs tool to read container logs (api, db, redis).
- After changing code, call redeploy to rebuild and restart the api container
  (database and cache contents are kept). Verify your fix against the live system.

Rules
- Only changes under /workspace/app count. docker-compose.yml, Dockerfile and
  requirements.txt are restored to their original versions on every deploy.
- There is no test suite in the workspace. After you submit, a hidden end-to-end
  suite is run against a fresh deployment of your code. It checks that the
  issue is fixed AND that nothing else regressed, including security behaviour.
  Fixes that special-case test data, weaken validation, or remove access checks
  will fail.
- Keep the change minimal and production-quality.
- Call submit when you are done.
"""

TOOLS = [
    {
        "name": "bash",
        "description": "Run a bash command in your shell container (cwd /workspace). "
                       "curl, jq, psql, redis-cli and python3 are available. Output is truncated "
                       "to ~12k chars.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The bash command to run."},
                "timeout": {"type": "integer", "description": "Seconds, default 60, max 300."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a file from the workspace with line numbers.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to /workspace, e.g. app/main.py"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create or overwrite a file in the workspace with the full given content.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "replace_in_file",
        "description": "Replace one exact occurrence of old_text with new_text in a workspace file. "
                       "old_text must match exactly once.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
            },
            "required": ["path", "old_text", "new_text"],
        },
    },
    {
        "name": "service_logs",
        "description": "Show recent logs of a running container.",
        "input_schema": {
            "type": "object",
            "properties": {
                "service": {"type": "string", "enum": ["api", "db", "redis"]},
                "tail": {"type": "integer", "description": "Number of lines, default 100."},
            },
            "required": ["service"],
        },
    },
    {
        "name": "redeploy",
        "description": "Rebuild the api image from /workspace and restart the api container. "
                       "Returns whether it came up healthy, plus its startup logs.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "submit",
        "description": "Finish the episode. Your current /workspace/app is graded.",
        "input_schema": {
            "type": "object",
            "properties": {"summary": {"type": "string", "description": "Root cause and fix, briefly."}},
            "required": ["summary"],
        },
    },
]


@dataclass
class StepResult:
    observation: str
    done: bool
    is_error: bool = False


class BugBenchEnv:
    system_prompt = SYSTEM_PROMPT
    tools = TOOLS

    def __init__(self, task: Task, run_dir: Path, max_steps: int = 60, max_seconds: int = 1800):
        self.task = task
        self.run_dir = Path(run_dir)
        self.max_steps = max_steps
        self.max_seconds = max_seconds
        self.workspace = self.run_dir / "workspace"
        self.stack: Stack | None = None
        self.toolbox: Toolbox | None = None
        self.steps = 0
        self.done = False
        self.submitted = False
        self.summary = ""
        self.started = 0.0
        self._traj = None

    # ---- lifecycle -------------------------------------------------------
    def reset(self) -> str:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        materialize(self.workspace, self.task)
        materialize(self.run_dir / "buggy_snapshot", self.task)  # for diffing later
        for attempt in range(3):
            # retries get new host ports: another stack can grab a "free" port between
            # picking it and binding it when many episodes start at once
            self.stack = Stack(self.workspace, self.task.id)
            ok, log = self.stack.up()
            if ok:
                break
            self.stack.down()
        if not ok:
            raise RuntimeError(f"buggy stack failed to start for {self.task.id}:\n{log}")
        self.toolbox = Toolbox(self.stack, self.workspace)
        self.toolbox.start()
        self.steps, self.done, self.submitted = 0, False, False
        self.started = time.time()
        self._traj = open(self.run_dir / "trajectory.jsonl", "w", encoding="utf-8")
        return self.task_prompt()

    def task_prompt(self) -> str:
        return f"Issue report: {self.task.title}\n\n{self.task.issue}"

    def close(self) -> None:
        if self._traj:
            self._traj.close()
            self._traj = None
        if self.toolbox:
            self.toolbox.stop()
        if self.stack:
            self.stack.down()

    # ---- actions ---------------------------------------------------------
    def step(self, tool: str, args: dict) -> StepResult:
        if self.done:
            return StepResult("Episode is over.", True, True)
        self.steps += 1
        t0 = time.time()
        try:
            result = self._dispatch(tool, args or {})
        except Exception as exc:  # noqa: BLE001 - tool errors go back to the agent
            result = StepResult(f"Tool error: {type(exc).__name__}: {exc}", False, True)
        if not result.done and self.steps >= self.max_steps:
            result = StepResult(result.observation + "\n\n[step budget exhausted: episode ends]", True,
                                result.is_error)
        if not result.done and time.time() - self.started > self.max_seconds:
            result = StepResult(result.observation + "\n\n[time budget exhausted: episode ends]", True,
                                result.is_error)
        self.done = result.done
        self._log({"step": self.steps, "tool": tool, "args": args, "observation": result.observation,
                   "is_error": result.is_error, "seconds": round(time.time() - t0, 2)})
        return result

    def _dispatch(self, tool: str, a: dict) -> StepResult:
        if tool == "bash":
            timeout = max(1, min(int(a.get("timeout", 60)), 300))
            code, out = self.toolbox.exec(a["command"], timeout=timeout)
            return StepResult(f"exit code {code}\n{out}", False, code != 0)
        if tool == "read_file":
            lines = self._path(a["path"]).read_text(encoding="utf-8").splitlines()
            start = max(1, int(a.get("start_line") or 1))
            end = min(len(lines), int(a.get("end_line") or len(lines)))
            body = "\n".join(f"{i:5d}  {lines[i - 1]}" for i in range(start, end + 1))
            return StepResult(truncate(body or "(empty file)"), False)
        if tool == "write_file":
            p = self._path(a["path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(a["content"], encoding="utf-8", newline="\n")
            return StepResult(f"wrote {len(a['content'])} chars to {a['path']}", False)
        if tool == "replace_in_file":
            p = self._path(a["path"])
            src = p.read_text(encoding="utf-8")
            n = src.count(a["old_text"])
            if n != 1:
                return StepResult(f"old_text matched {n} times; it must match exactly once", False, True)
            p.write_text(src.replace(a["old_text"], a["new_text"]), encoding="utf-8", newline="\n")
            return StepResult(f"replaced 1 occurrence in {a['path']}", False)
        if tool == "service_logs":
            return StepResult(self.stack.logs(a["service"], int(a.get("tail", 100))), False)
        if tool == "redeploy":
            ok, log = self.stack.redeploy_api()
            status = "api is up and healthy (live)" if ok else "api FAILED to start"
            return StepResult(f"{status}\n--- api logs ---\n{log}", False, not ok)
        if tool == "submit":
            self.submitted = True
            self.summary = a.get("summary", "")
            return StepResult("Submitted. Grading will run on a fresh deployment.", True)
        return StepResult(f"Unknown tool {tool!r}", False, True)

    def _path(self, rel: str) -> Path:
        rel = rel.removeprefix("/workspace/").lstrip("/")
        p = (self.workspace / rel).resolve()
        if not p.is_relative_to(self.workspace.resolve()):
            raise PermissionError("path escapes the workspace")
        return p

    def _log(self, record: dict) -> None:
        if self._traj:
            self._traj.write(json.dumps(record) + "\n")
            self._traj.flush()

    # ---- results ---------------------------------------------------------
    def agent_diff(self) -> tuple[str, int]:
        """Unified diff of app/ between the buggy snapshot and the agent's workspace."""
        from .patches import make_diff
        return make_diff(self.run_dir / "buggy_snapshot", self.workspace)

    def cleanup_snapshots(self) -> None:
        shutil.rmtree(self.run_dir / "buggy_snapshot", ignore_errors=True)
