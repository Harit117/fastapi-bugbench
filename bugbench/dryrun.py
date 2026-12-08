"""Free dry-run of the Claude agent loop: no API calls, no cost.

A scripted stand-in replaces the Anthropic client. It "plays" one realistic
debugging session on the pagination-offset task against the LIVE stack, and
records every request the agent loop sends it. Afterwards we check:

  1. the episode ran end to end (deploy, tools, redeploy, submit, grading)
  2. every request would be valid for the real Messages API (role order,
     each tool_use answered by a tool_result with the same id, all results
     of one turn in ONE user message, errors flagged with is_error)
  3. the loop's control paths work: tool errors, parallel tool calls,
     a turn that ends without submitting (nudge), and submit ending the run
  4. the grader scores the stand-in's fix as resolved

It says nothing about how good Claude is: the "model" here is a script.
"""
import json
from datetime import datetime
from types import SimpleNamespace

from . import RUNS_DIR
from .env import TOOLS

SEED_AND_COMPARE = r"""
TOKEN=$(curl -s -X POST "$API_URL/auth/login" -H 'content-type: application/json' \
  -d '{"username":"admin","password":"admin-pass-123"}' | jq -r .access_token)
for i in 1 2 3 4; do
  curl -s -o /dev/null -X POST "$API_URL/products" -H "authorization: Bearer $TOKEN" \
    -H 'content-type: application/json' -d "{\"name\":\"dry$i\",\"price\":\"1.00\",\"stock\":1}"
done
echo "api page1: $(curl -s "$API_URL/products?page=1&size=2" | jq -c '[.items[].id]')"
echo "db first2: [$(psql -Atc 'select id from products order by id limit 2' | paste -sd,)]"
"""
COMPARE = r"""
echo "api page1: $(curl -s "$API_URL/products?page=1&size=2" | jq -c '[.items[].id]')"
echo "db first2: [$(psql -Atc 'select id from products order by id limit 2' | paste -sd,)]"
"""


def _text(t):
    return SimpleNamespace(type="text", text=t)


def _tool(i, name, args):
    return SimpleNamespace(type="tool_use", id=f"toolu_dry_{i:02d}", name=name, input=args)


# Each entry is one model response. (label, blocks)
SCRIPT = [
    ("investigate: seed data, compare API page 1 with the database",
     [_text("Let me reproduce: compare page 1 with the lowest ids in the DB."),
      _tool(1, "bash", {"command": SEED_AND_COMPARE})]),
    ("parallel calls: read the router and the api logs in one turn",
     [_tool(2, "read_file", {"path": "app/routers/products.py", "start_line": 18, "end_line": 30}),
      _tool(3, "service_logs", {"service": "api", "tail": 5})]),
    ("bad call: path outside the workspace (must come back as an error)",
     [_tool(4, "read_file", {"path": "../../etc/passwd"})]),
    ("fix the offset",
     [_text("offset should be (page - 1) * size."),
      _tool(5, "replace_in_file", {"path": "app/routers/products.py",
                                   "old_text": "    offset = page * size\n",
                                   "new_text": "    offset = (page - 1) * size\n"})]),
    ("redeploy", [_tool(6, "redeploy", {})]),
    ("verify against the live system", [_tool(7, "bash", {"command": COMPARE})]),
    ("end turn WITHOUT submitting (agent loop must nudge)",
     [_text("The first page now starts at the lowest id. I think we're done.")]),
    ("submit", [_tool(8, "submit", {"summary": "offset used page*size; fixed to (page-1)*size"})]),
]


class ScriptedClient:
    """Duck-types anthropic.Anthropic().messages.create for the agent loop."""

    def __init__(self):
        self.requests: list[dict] = []
        self.turn = 0
        self.messages = self

    def create(self, **kwargs):
        # snapshot: the loop keeps appending to the same list
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        if self.turn >= len(SCRIPT):
            raise RuntimeError("agent kept calling the model after the script ended")
        _, blocks = SCRIPT[self.turn]
        self.turn += 1
        has_tool = any(b.type == "tool_use" for b in blocks)
        return SimpleNamespace(
            content=blocks, stop_reason="tool_use" if has_tool else "end_turn",
            usage=SimpleNamespace(input_tokens=1000, output_tokens=100,
                                  cache_read_input_tokens=0, cache_creation_input_tokens=0))


def _blocks(content):
    return content if isinstance(content, list) else []


def _get(block, key):
    return block.get(key) if isinstance(block, dict) else getattr(block, key, None)


def check_protocol(client: ScriptedClient) -> list[tuple[str, bool, str]]:
    checks = []
    first = client.requests[0]
    checks.append(("request carries system prompt, all 7 tools, adaptive thinking, effort",
                   bool(first.get("system")) and len(first.get("tools", [])) == len(TOOLS)
                   and first.get("thinking") == {"type": "adaptive"}
                   and "effort" in first.get("output_config", {}), ""))
    final = client.requests[-1]["messages"]
    roles_ok = final[0]["role"] == "user" and all(
        a["role"] != b["role"] for a, b in zip(final, final[1:]))
    checks.append(("roles alternate user/assistant, starting with user", roles_ok, ""))

    pairing_ok, detail, errors_flagged = True, [], {}
    for i, m in enumerate(final):
        if m["role"] != "assistant":
            continue
        ids = [_get(b, "id") for b in _blocks(m["content"]) if _get(b, "type") == "tool_use"]
        if not ids:
            continue
        nxt = final[i + 1] if i + 1 < len(final) else None
        res = [b for b in _blocks(nxt["content"])] if nxt else []
        got = [b["tool_use_id"] for b in res if b.get("type") == "tool_result"]
        if got != ids or len(res) != len(ids):
            pairing_ok = False
            detail.append(f"turn {i}: tool_use {ids} answered by {got}")
        for b in res:
            errors_flagged[b["tool_use_id"]] = bool(b.get("is_error"))
    checks.append(("every tool_use answered by a tool_result with the same id, "
                   "all results of a turn in one message", pairing_ok, "; ".join(detail)))
    checks.append(("2 parallel tool calls answered together",
                   any(len([b for b in _blocks(m["content"]) if _get(b, "type") == "tool_use"]) == 2
                       for m in final if m["role"] == "assistant"), ""))
    checks.append(("bad path came back as is_error=True", errors_flagged.get("toolu_dry_04") is True, ""))
    checks.append(("good calls not flagged as errors",
                   all(not errors_flagged.get(f"toolu_dry_{i:02d}") for i in (2, 3, 5, 6)), ""))
    nudged = any(m["role"] == "user" and isinstance(m["content"], str) and "call submit" in m["content"]
                 for m in final[1:])
    checks.append(("turn ending without submit triggered the nudge", nudged, ""))
    checks.append(("loop stopped after submit (no extra model calls)",
                   client.turn == len(SCRIPT) and len(client.requests) == len(SCRIPT), ""))
    return checks


def tool_observations(client: ScriptedClient) -> dict[str, str]:
    out = {}
    for m in client.requests[-1]["messages"]:
        if m["role"] == "user" and isinstance(m["content"], list):
            for b in m["content"]:
                out[b["tool_use_id"]] = str(b["content"])
    return out


def run_dryrun(task_id: str = "pagination-offset") -> bool:
    from .__main__ import run_one  # reuse the exact production episode path
    from .tasks import load_task

    task = load_task(task_id)
    client = ScriptedClient()
    run_root = RUNS_DIR / "_dryrun" / f"{datetime.now():%Y%m%d-%H%M%S}"
    result = run_one(task, "claude", {"client": client, "model": "scripted-stand-in", "effort": "high"},
                     run_root, max_steps=60, max_seconds=1800)
    checks = check_protocol(client)
    checks.append(("episode finished without harness error", result["harness_error"] is None,
                   (result["harness_error"] or "")[-400:]))
    checks.append(("agent submitted", result["submitted"], ""))
    checks.append(("grader: fresh deploy, hidden suite, task RESOLVED", result["resolved"],
                   f"F2P {result['f2p_passed']}/{result['f2p_total']} P2P {result['p2p_passed']}/{result['p2p_total']}"))
    obs = tool_observations(client)

    def pair(o):
        vals = dict(line.split(": ", 1) for line in o.splitlines() if line.startswith(("api page1", "db first2")))
        return vals.get("api page1"), vals.get("db first2")

    before, after = pair(obs.get("toolu_dry_01", "")), pair(obs.get("toolu_dry_07", ""))
    checks.append(("agent's shell could SEE the bug on the live system (API page 1 != DB first rows)",
                   bool(before[0]) and before[0] not in ("[]", None) and before[0] != before[1], str(before)))
    checks.append(("after the fix + redeploy, the live system agrees",
                   bool(after[0]) and after[0] not in ("[]", None) and after[0] == after[1], str(after)))

    print(f"\nDry-run of the Claude agent loop on '{task_id}' (scripted stand-in, no API calls)\n")
    for label, _ in SCRIPT:
        print(f"  model turn: {label}")
    print("\nWhat the live system answered:")
    print("  before fix  ->", " | ".join(line for line in obs.get("toolu_dry_01", "").splitlines()
                                       if line.startswith(("api", "db"))))
    print("  bad path    ->", obs.get("toolu_dry_04", "")[:80])
    print("  redeploy    ->", obs.get("toolu_dry_06", "").splitlines()[0] if obs.get("toolu_dry_06") else "")
    print("  after fix   ->", " | ".join(line for line in obs.get("toolu_dry_07", "").splitlines()
                                       if line.startswith(("api", "db"))))
    print(f"\nSteps used: {result['steps']} | lines changed: {result['lines_changed']} | "
          f"model calls: {len(client.requests)}\n")
    ok = True
    for name, passed, detail in checks:
        ok &= bool(passed)
        print(f"  [{'PASS' if passed else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    (run_root / "dryrun_checks.json").write_text(
        json.dumps([{"check": n, "passed": bool(p), "detail": d} for n, p, d in checks], indent=2),
        encoding="utf-8")
    print(f"\nTrajectory: {run_root / task_id / 'trajectory.jsonl'}")
    print("RESULT:", "ALL CHECKS PASSED" if ok else "SOME CHECKS FAILED")
    return ok
