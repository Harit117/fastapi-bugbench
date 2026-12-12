# Connecting your agent

Every agent gets the same sandbox and the same tools, however it connects:

| tool | what it does |
|---|---|
| `bash` | runs a command in a container on the service network (curl, jq, psql, redis-cli, python3) |
| `read_file`, `write_file`, `replace_in_file` | edit the code under `/workspace` |
| `service_logs` | logs of the `api`, `db` or `redis` container |
| `redeploy` | rebuild and restart the API with your changes (data is kept) |
| `submit` | end the episode; the code is graded on a fresh deployment |

Budgets: 60 tool calls and 30 minutes per task (`--max-steps`, `--max-seconds`).

## 1. Python class

[`python_agent/my_agent.py`](python_agent/my_agent.py) is a template. The
interface is documented in [`bugbench/agent_api.py`](../bugbench/agent_api.py):

```python
class MyAgent:
    def __init__(self, **kwargs): ...           # from --agent-arg key=value
    def run(self, env, prompt) -> dict:         # prompt = the issue report
        result = env.step("bash", {"command": "curl -s $API_URL/health/ready"})
        ...
        env.step("submit", {"summary": "root cause and fix"})
        return {"usage": {"input_tokens": ..., "output_tokens": ...}}
```

`env.system_prompt` and `env.tools` (JSON Schema, Anthropic format;
`agent_api.to_openai_tools()` converts them) give you the instructions and tool
definitions to hand your model. [`bugbench/agents/claude.py`](../bugbench/agents/claude.py)
is a complete model-driven agent.

```bash
python -m bugbench run --agent examples/python_agent/my_agent.py:MyAgent --label my-agent
python -m bugbench run --agent mypackage.agent:Agent --agent-arg model=foo --agent-arg temperature=0
```

## 2. Any program, over MCP

With `--agent-cmd`, the harness starts an MCP server (Streamable HTTP on
127.0.0.1) for each task and launches your command. Your program calls the
tools above plus `get_task` (instructions + issue report), and must call
`submit`. It is stopped shortly after it submits, or when the time budget runs out.

| placeholder | environment variable | value |
|---|---|---|
| `{mcp_url}` | `BUGBENCH_MCP_URL` | `http://127.0.0.1:<port>/mcp` |
| `{mcp_config}` | `BUGBENCH_MCP_CONFIG` | a JSON file `{"mcpServers": {"bugbench": {"type": "http", "url": ...}}}` |
| `{prompt_file}` | `BUGBENCH_PROMPT_FILE` | instructions + issue as Markdown |
| `{task_id}` | `BUGBENCH_TASK` | the task id |
| `{run_dir}` | `BUGBENCH_RUN_DIR` | where results for this task are written |
| `{python}` | | the harness's Python interpreter |
| | `BUGBENCH_USAGE_FILE` | optional: write `{"input_tokens": .., "output_tokens": ..}` here |

Path placeholders are inserted shell-quoted, so folders with spaces work.
The command runs from the directory you started `bugbench` in; its output is
saved as `agent_output.txt` next to the task's results.

[`mcp_agent/scripted_mcp_agent.py`](mcp_agent/scripted_mcp_agent.py) is a
minimal MCP client (a script, no model) that solves `pagination-offset`:

```bash
python -m bugbench run --agent-cmd "{python} examples/mcp_agent/scripted_mcp_agent.py" \
    --label scripted-mcp --tasks pagination-offset
```

### Recipe: Claude Code

Claude Code can be benchmarked headless. Turn off its built-in tools so it can
only act through the sandbox (`--tools ""`), and allow the `bugbench` server's tools:

```bash
python -m bugbench run --label claude-code --workers 1 --agent-cmd \
  "claude -p \"Call get_task on the bugbench MCP server, then solve the task. Finish with submit.\" \
   --mcp-config {mcp_config} --strict-mcp-config --tools \"\" \
   --allowedTools mcp__bugbench --permission-mode dontAsk --max-budget-usd 5"
```

This uses your Claude Code login and is billed like any other Claude Code use.
The same pattern works for other CLI agents that accept an MCP config.

## 3. Interactive

```bash
python -m bugbench serve --task cache-stale-after-update
```

deploys one task, prints the MCP URL (and a `claude mcp add` line), and waits
until something calls `submit` (or you press Ctrl+C), then grades it like any
run. Useful for trying an IDE agent or debugging your own MCP client. Interactive
sessions are not leaderboard entries.
