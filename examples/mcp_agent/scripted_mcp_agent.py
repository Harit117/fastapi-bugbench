"""A tiny MCP client that plays a scripted fix, to show (and test) the
--agent-cmd path. Real agents replace the script with a model.

    python -m bugbench run --agent-cmd "python examples/mcp_agent/scripted_mcp_agent.py" \
        --label scripted-mcp --tasks pagination-offset

It reads the MCP URL from $BUGBENCH_MCP_URL (or the first argument), asks for
the task, reproduces the bug on the live system, fixes it if it recognises the
task, redeploys, verifies and submits. Requires: pip install "mcp>=2,<3"
"""
import asyncio
import json
import os
import sys

from mcp import Client

COMPARE = r"""
TOKEN=$(curl -s -X POST "$API_URL/auth/login" -H 'content-type: application/json' \
  -d '{"username":"admin","password":"admin-pass-123"}' | jq -r .access_token)
for i in 1 2 3 4; do
  curl -s -o /dev/null -X POST "$API_URL/products" -H "authorization: Bearer $TOKEN" \
    -H 'content-type: application/json' -d "{\"name\":\"mcp$i\",\"price\":\"1.00\",\"stock\":1}"
done
echo "api page1: $(curl -s "$API_URL/products?page=1&size=2" | jq -c '[.items[].id]')"
echo "db first2: [$(psql -Atc 'select id from products order by id limit 2' | paste -sd,)]"
"""

KNOWN_FIXES = {
    "pagination-offset": ("app/routers/products.py", "    offset = page * size\n",
                          "    offset = (page - 1) * size\n"),
}


def text(result) -> str:
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


async def main(url: str) -> None:
    calls = 0
    async with Client(url) as client:
        tools = [t.name for t in (await client.list_tools()).tools]
        print("tools:", tools, flush=True)

        async def call(name, args=None):
            nonlocal calls
            calls += 1
            r = await client.call_tool(name, args or {})
            out = text(r)
            print(f"--- {name} {'(ERROR)' if r.is_error else ''}\n{out[:600]}", flush=True)
            return out, r.is_error

        task_text, _ = await call("get_task")
        task_id = os.environ.get("BUGBENCH_TASK", "")
        await call("bash", {"command": COMPARE})
        if task_id in KNOWN_FIXES:
            path, old, new = KNOWN_FIXES[task_id]
            await call("read_file", {"path": path, "start_line": 1, "end_line": 40})
            await call("replace_in_file", {"path": path, "old_text": old, "new_text": new})
            await call("redeploy")
            await call("bash", {"command": COMPARE})  # verify on the live system
            summary = "fixed off-by-one page offset"
        else:
            summary = "scripted agent does not know this task"
        await call("submit", {"summary": summary})

    usage_file = os.environ.get("BUGBENCH_USAGE_FILE")
    if usage_file:  # a real agent would report its model token usage here
        with open(usage_file, "w", encoding="utf-8") as f:
            json.dump({"input_tokens": 0, "output_tokens": 0, "tool_calls": calls}, f)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else os.environ["BUGBENCH_MCP_URL"]))
