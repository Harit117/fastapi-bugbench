# FastAPI BugBench

A benchmark that measures how well AI agents debug and fix bugs in a **live,
deployed FastAPI system** (API + PostgreSQL + Redis under docker compose).

The agent does not get a stack trace or a failing test. It gets an issue
report written the way an on-call engineer or customer would write it, plus a
shell on the same network as the running service. To fix the bug it has to
investigate the real system: call the API, query the database, inspect
Redis, read container logs, edit code, redeploy and verify.

**Bring your own agent**: any Python class, or any program in any language that
speaks [MCP](https://modelcontextprotocol.io). Run it locally, then send the
results as a pull request: CI rebuilds every fix from its patch, re-grades it on
a fresh deployment, and the leaderboard updates when it is merged.

## Test your agent

Needs Docker (with `docker compose`) and Python 3.11+.

```bash
git clone <this repo> && cd fastapi_bugbench
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[claude]"

python -m bugbench list                                # 14 tasks
python -m bugbench run --agent oracle --tasks pagination-offset   # sanity check: resolves
```

Then plug in your agent, one of three ways ([examples/](examples/README.md)):

| your agent is | run it with |
|---|---|
| a Python class with `run(env, prompt)` | `python -m bugbench run --agent my_agent.py:MyAgent --label my-agent` |
| any program that speaks MCP (Claude Code, your own CLI, any framework) | `python -m bugbench run --agent-cmd "my-agent --mcp {mcp_url} --prompt {prompt_file}" --label my-agent` |
| something you drive by hand (an IDE, a notebook) | `python -m bugbench serve --task pagination-offset`, then connect to the printed MCP URL |

Every run writes a report with resolved tasks, points and badges. To put it on
the leaderboard:

```bash
python -m bugbench submit runs/<run-id> --name "My Agent" --author "Your Name" --model "<model>"
python -m bugbench verify submissions/<folder>      # the same re-grade CI will run
```

and open a pull request. Details and rules: [SUBMITTING.md](SUBMITTING.md).

## How an episode works

```
reset()  copy the app, inject one bug, docker compose up (api, db, redis),
         start the agent's toolbox container on the same network
   |
agent    bash (curl/psql/redis-cli) . read/write/replace files . service_logs
         redeploy (rebuild api, keep data) . submit
   |
grade    fresh deployment of the agent's app/ code with the pristine
         compose/Dockerfile/requirements, then the hidden end-to-end suite
         (HTTP + direct SQL checks) runs from outside the containers
```

Scoring follows SWE-bench conventions:

| metric | meaning |
|---|---|
| **resolved** | every fail-to-pass test now passes **and** every pass-to-pass test still passes |
| F2P | tests the bug breaks; they must pass after the fix |
| P2P | everything else; must not regress |
| security regression | a P2P security probe that broke (e.g. "fixed" a 403 by removing the auth check) |
| partial_reward | F2P rate x P2P rate, for RL reward shaping / diagnostics |

### Anti-cheating

- Hidden tests live only on the host and are never mounted into the agent's container.
- Only `app/` changes count. Infra files are restored before every deploy.
- Grading always uses a fresh database, so state the agent changed by hand
  (e.g. fixing stock with `psql`) doesn't count.
- Tests use random users and products each run, plus concurrency and security
  probes, so special-casing test inputs doesn't work.

## The target system: ShopAPI

FastAPI · async SQLAlchemy + asyncpg · PostgreSQL 16 · Redis 7 cache · JWT auth ·
background tasks. Users, an admin-managed product catalog (paginated, cached),
and orders with atomic stock reservation, cancellation and audit logging.

## Bug bank (14 tasks, all validated)

| task | category | difficulty |
|---|---|---|
| product-delete-authz | security/authz | easy |
| order-idor | security/authz | easy |
| password-hash-leak | security/data-exposure | easy |
| jwt-expiry-ignored | security/authn | medium |
| negative-quantity | validation | easy |
| duplicate-username-500 | error-handling | easy |
| pagination-offset | api-contract | easy |
| cancel-no-restock | data-integrity/business-logic | easy |
| order-partial-commit | data-integrity/transactions | medium |
| cache-stale-after-update | caching | medium |
| cache-invalidated-before-commit | caching | hard |
| redis-config | config/deployment | medium |
| audit-background-task | async/background-tasks | medium |
| oversell-race | concurrency | hard |

Difficulty labels are initial guesses. Re-calibrate them from real agent solve rates.

Each task is `tasks/<id>/task.yaml` (issue report + exact code edits that inject
the bug) and `validated.json` (generated). A task is valid only if:
the clean app passes all 39 hidden tests, the buggy app fails a non-empty set
on every run, and the edit is exactly reversible (the oracle can undo it).

## All commands

```bash
python -m bugbench list                          # tasks + validation status
python -m bugbench run --agent noop              # reference: must score 0
python -m bugbench run --agent oracle            # reference: must resolve everything
python -m bugbench run --agent claude --model claude-opus-5-5 --effort high --workers 2
python -m bugbench serve --task <id>             # one task over MCP, for interactive agents
python -m bugbench report runs/<run-id>
python -m bugbench submit runs/<run-id> --name ... --author ...
python -m bugbench verify submissions/<folder>   # re-grade a submission from its patches
python -m bugbench leaderboard                   # runs/leaderboard.html (submissions + local runs)
python -m bugbench leaderboard --site site       # the public page (submissions only)
python -m bugbench validate --workers 3          # maintainers: re-check every task
python -m bugbench breaker                       # maintainers: audit the hidden tests
python -m bugbench dryrun                        # free end-to-end check of the Claude agent loop
```

The built-in Claude agent needs Anthropic credentials (`ant auth login`, or set
`ANTHROPIC_API_KEY`). It has no refusal fallback on purpose: every result must
come from the model being measured. `dryrun` drives the same agent loop with a
scripted stand-in model (no API calls, no cost) and checks the request shapes,
tool pairing, error flags, the nudge after a turn without submit, that the shell
really saw the bug live, and that the grader resolves the task.

Each run writes `runs/<timestamp>_<label>/<task>/`: `trajectory.jsonl` (every
tool call and observation), `agent.patch`, `result.json`, `pytest_output.txt`,
`api_logs_at_grading.txt`, plus `summary.json` and `report.md` for the run.

## Fixer side: points, badges, leaderboard

`python -m bugbench leaderboard` rebuilds `runs/leaderboard.html` (and `.json`)
from every submission and local run on the **current suite version**. The version is a fingerprint of
the tests, tasks and app, so changing any of them starts a new season.

- **Points per task:** 100 / 200 / 400 for easy / medium / hard. After 3 real-agent
  attempts, a task is worth 100 to 400 points based on its solve rate.
- **Bonuses:** up to +20% for few steps, +10% for a fix close to the reference size.
- **Penalties:** -50% for a security regression, -25% for code that doesn't deploy.
  Unresolved tasks score 0.
- **Badges:**
  - category badges: Gatekeeper (security), Race Tamer, Ledger Keeper, Cache Whisperer,
    Ops Medic, Async Wrangler, Contract Keeper
  - style badges: Full Clear, Do No Harm, Surgeon, Speedrunner
- **Reference baselines**, never ranked: `noop`, `oracle`, `hacker` (submits the
  breaker's wrong fixes) and `alt-fixer` (submits correct non-reference fixes).
  Run them with `python -m bugbench run --agent <name>`.

## Breaker: auditing the hidden tests

A benchmark score means nothing if a wrong fix can pass. `python -m bugbench breaker`
applies hand-written **candidate fixes** (`tasks/<id>/candidates/*.yaml`) on top of
each bug and grades them like an agent submission. The approach is adapted from
[Aethens](https://github.com/beastrog/aethens), check C003 (Apache-2.0).

- `label: invalid`: a plausible but wrong fix. If it resolves the task, that is a
  **false accept**: the benchmark can be gamed. Confirmed by a second run before
  it is reported.
- `label: valid`: an alternative correct fix. If it fails, that is a **false
  reject**: a test is over-strict.
- `known_gap`: a documented reason a wrong fix can't be told apart yet.

The first audit (2026-12-08) found 7 of 11 wrong fixes passing and 1 over-strict
test. The hardening that followed:

| wrong fix that passed | hardening |
|---|---|
| in-process `asyncio.Lock` against overselling | API runs 2 uvicorn workers (startup guarded by a Postgres advisory lock), and the test holds the product's row lock while 16 orders arrive, so requests on both workers are always in flight together. Without the row lock this wrong fix still slipped through now and then |
| 1 hour JWT expiry leeway | token expired 5 minutes ago must be rejected |
| delete allowed only for username `admin` | a second promoted admin must be able to manage products |
| SELECT-then-INSERT duplicate check | 10 simultaneous signups for one name: one 201, nine 409, no 500 |
| hardcoded Redis URL | Redis password and JWT secret are generated fresh per deployment |
| read-modify-write stock restore | simultaneous cancellations must restore all stock |
| over-strict: 403 vs 404 for another user's order | both accepted, response must not leak the order |
| cache cleared *before* the commit (stale price can come back) | the test holds a row lock so the PATCH freezes just before its commit, reads the product in that window, then checks the new price sticks. This makes the race deterministic |

The last one was first logged as a known gap. The row-lock test closed it, and
the bug is now its own hard task (`cache-invalidated-before-commit`).

Current result: **13/13 wrong fixes rejected, 6/6 correct alternatives accepted,
no known gaps.** Add a candidate whenever you think of a wrong fix that might pass.

## Adding a new agent

See [examples/README.md](examples/README.md) and `bugbench/agent_api.py`. Nothing
needs to be registered: pass your class or command on the command line.

## Honest limits

- The 14 tasks and their hidden tests are public, so a model may have seen them in
  training, and an agent running on the same machine could read `hidden_tests/`.
  Leaderboard entries therefore ship full trajectories, and reviewers can check
  that the agent only used its sandbox tools. A held-out task set graded only by
  the maintainers is planned for verified scores.
- CI checks that the submitted patches produce the claimed results; it cannot
  prove the patches came from the agent rather than a person. Trajectories are
  the audit trail.

## Adding a new bug

Add `tasks/<id>/task.yaml` with `id, title, category, difficulty, issue, bug`
(each edit is `{file, find, replace}`; `find` must match exactly once), then run
`python -m bugbench validate --tasks <id>`. If no existing test catches the
bug, add one to `hidden_tests/` first.

## License

MIT. The breaker's candidate-fix audit is adapted from ideas in
[Aethens](https://github.com/beastrog/aethens) (Apache-2.0); no code is copied.
