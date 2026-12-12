"""Expose one episode's tools over MCP so agents in any language or framework
can be benchmarked.

Two ways to use it:

  python -m bugbench run --agent-cmd "<command>"   # batch: your CLI is launched per task
  python -m bugbench serve --task <id>             # interactive: connect any MCP client

The MCP server speaks Streamable HTTP on 127.0.0.1 and offers exactly the tools
the built-in agents get (bash, read_file, write_file, replace_in_file,
service_logs, redeploy, submit) plus get_task, which returns the instructions
and the issue report. Every call goes through BugBenchEnv.step, so budgets,
the trajectory log and grading are identical for every kind of agent.
"""
import json
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import anyio
import mcp_types as types
import uvicorn
from mcp.server.lowlevel import Server

from .docker_utils import free_port
from .env import TOOLS

GET_TASK_TOOL = {
    "name": "get_task",
    "description": "Return your instructions and the issue report for this episode. Call this first.",
    "input_schema": {"type": "object", "properties": {}},
}

PLACEHOLDERS = ("mcp_url", "prompt_file", "mcp_config", "task_id", "run_dir", "python")


def full_prompt(env, issue: str) -> str:
    return (f"{env.system_prompt}\n"
            "Your tools are provided by the MCP server named `bugbench`. Use them for everything:\n"
            "the shell, file edits, logs and redeploys all happen inside the benchmark sandbox.\n"
            "Finish by calling the `submit` tool.\n\n"
            f"{issue}\n")


class EpisodeMCPServer:
    """Streamable-HTTP MCP server bound to one BugBenchEnv, run in a thread."""

    def __init__(self, env, prompt: str, host: str = "127.0.0.1", port: int | None = None):
        self.env, self.prompt = env, prompt
        self.host, self.port = host, port or free_port()
        self.url = f"http://{host}:{self.port}/mcp"
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    # -- MCP handlers --------------------------------------------------------
    async def _list_tools(self, ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=[
            types.Tool(name=t["name"], description=t["description"], input_schema=t["input_schema"])
            for t in [GET_TASK_TOOL, *TOOLS]])

    async def _call_tool(self, ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        name, args = params.name, dict(params.arguments or {})
        if name == "get_task":
            text, is_error = full_prompt(self.env, self.prompt), False
        else:
            r = await anyio.to_thread.run_sync(self._step, name, args)
            text, is_error = r.observation, r.is_error
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=is_error)

    def _step(self, name: str, args: dict):
        with self._lock:  # tools mutate one shared sandbox: run them one at a time
            r = self.env.step(name, args)
            if self.env.done:
                self.done.set()
            return r

    # -- lifecycle -------------------------------------------------------------
    def start(self) -> "EpisodeMCPServer":
        server = Server("bugbench", version="1",
                        instructions="FastAPI BugBench episode. Call get_task first; finish with submit.",
                        on_list_tools=self._list_tools, on_call_tool=self._call_tool)
        app = server.streamable_http_app(host=self.host)
        self._server = uvicorn.Server(uvicorn.Config(app, host=self.host, port=self.port,
                                                     log_level="warning", lifespan="on"))
        self._thread = threading.Thread(target=self._server.run, daemon=True, name=f"mcp-{self.port}")
        self._thread.start()
        deadline = time.time() + 20
        while not self._server.started:
            if time.time() > deadline or not self._thread.is_alive():
                raise RuntimeError(f"MCP server failed to start on {self.url}")
            time.sleep(0.05)
        return self

    def stop(self) -> None:
        if self._server:
            self._server.should_exit = True
        if self._thread:
            self._thread.join(timeout=10)

    def write_client_files(self, run_dir: Path) -> dict[str, str]:
        """prompt + MCP config files for CLI agents; returns placeholder values."""
        prompt_file = run_dir / "agent_prompt.md"
        prompt_file.write_text(full_prompt(self.env, self.prompt), encoding="utf-8")
        cfg = run_dir / "mcp_config.json"
        cfg.write_text(json.dumps({"mcpServers": {"bugbench": {"type": "http", "url": self.url}}}, indent=2),
                       encoding="utf-8")
        return {"mcp_url": self.url, "prompt_file": str(prompt_file), "mcp_config": str(cfg),
                "task_id": self.env.task.id, "run_dir": str(run_dir), "python": sys.executable}


PATH_PLACEHOLDERS = ("prompt_file", "mcp_config", "run_dir", "python")


def _shell_quote(value: str) -> str:
    if sys.platform == "win32":
        return '"' + value.replace('"', '\\"') + '"'
    return shlex.quote(value)


def fill_placeholders(command: str, values: dict[str, str]) -> str:
    """Substitute {placeholders}. Paths are shell-quoted so folders with spaces work,
    unless the user already wrapped the placeholder in quotes."""
    for key in PLACEHOLDERS:
        token, raw = "{" + key + "}", values[key]
        if key in PATH_PLACEHOLDERS:
            for q in ('"', "'"):
                command = command.replace(q + token + q, q + raw + q)
            raw = _shell_quote(raw)
        command = command.replace(token, raw)
    return command


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


class CommandAgent:
    """Runs an external program per task. The program gets the episode's MCP
    server and must finish by calling its submit tool.

    Placeholders in the command: {mcp_url} {prompt_file} {mcp_config} {task_id} {run_dir}
    {python} (the harness's interpreter). Path placeholders are inserted shell-quoted.
    The same values are in the environment as BUGBENCH_MCP_URL, BUGBENCH_PROMPT_FILE,
    BUGBENCH_MCP_CONFIG, BUGBENCH_TASK, BUGBENCH_RUN_DIR. The program may write token usage as
    JSON ({"input_tokens": .., "output_tokens": ..}) to $BUGBENCH_USAGE_FILE.
    """

    name = "command"

    def __init__(self, command: str, grace_seconds: int = 15, **_):
        self.command = command
        self.grace_seconds = grace_seconds

    def run(self, env, prompt: str) -> dict:
        server = EpisodeMCPServer(env, prompt).start()
        try:
            values = server.write_client_files(env.run_dir)
            cmd = fill_placeholders(self.command, values)
            usage_file = env.run_dir / "agent_usage.json"
            cwd = Path.cwd()  # where `bugbench run` was started, so relative paths in the command work
            child_env = {**os.environ, "BUGBENCH_MCP_URL": values["mcp_url"],
                         "BUGBENCH_PROMPT_FILE": values["prompt_file"],
                         "BUGBENCH_MCP_CONFIG": values["mcp_config"], "BUGBENCH_TASK": env.task.id,
                         "BUGBENCH_RUN_DIR": values["run_dir"], "BUGBENCH_USAGE_FILE": str(usage_file)}
            log_path = env.run_dir / "agent_output.txt"
            started = time.time()
            with open(log_path, "wb") as log:
                proc = subprocess.Popen(cmd, shell=True, cwd=cwd, env=child_env, stdout=log,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                        start_new_session=(sys.platform != "win32"))
                outcome = "exited"
                while proc.poll() is None:
                    if server.done.wait(timeout=1):
                        # submitted (or budget hit): give the program a moment to exit by itself
                        try:
                            proc.wait(timeout=self.grace_seconds)
                        except subprocess.TimeoutExpired:
                            outcome = "stopped after submit"
                        break
                    if time.time() - started > env.max_seconds:
                        outcome = "time budget exhausted"
                        break
                _kill_tree(proc)
            info = {"command": self.command, "exit_code": proc.returncode, "outcome": outcome,
                    "output_file": log_path.name}
            if usage_file.exists():
                try:
                    info["usage"] = json.loads(usage_file.read_text(encoding="utf-8"))
                except ValueError:
                    info["usage_error"] = "agent_usage.json is not valid JSON"
            return info
        finally:
            server.stop()


class ServeAgent:
    """Interactive mode: prints connection details and waits for any MCP client
    (Claude Code, Cursor, an IDE, a notebook) to solve the task and submit."""

    name = "serve"

    def __init__(self, **_):
        pass

    def run(self, env, prompt: str) -> dict:
        server = EpisodeMCPServer(env, prompt).start()
        try:
            values = server.write_client_files(env.run_dir)
            print(f"""
==========================================================================
 Task {env.task.id} is deployed. Connect your agent to the MCP server:

   URL      {server.url}
   Config   {values['mcp_config']}
   Prompt   {values['prompt_file']}

 Claude Code:  claude mcp add --transport http bugbench {server.url}
 Then give the agent the prompt file (or tell it to call get_task).
 Waiting for the agent to call submit (Ctrl+C to stop and grade as is) ...
==========================================================================
""", flush=True)
            try:
                while not server.done.wait(timeout=1):
                    pass
                outcome = "submitted" if env.submitted else "budget exhausted"
            except KeyboardInterrupt:
                outcome = "interrupted"
            return {"outcome": outcome}
        finally:
            server.stop()
