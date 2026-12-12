"""FastAPI BugBench CLI.

  python -m bugbench list
  python -m bugbench validate [--tasks a b] [--workers 3]
  python -m bugbench run --agent {noop,oracle,claude} [--model M] [--effort E] [--tasks ...] [--workers N]
  python -m bugbench report runs/<run-id>
"""
import argparse
import json
import time
import traceback
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from . import RUNS_DIR, TARGET_APP
from .agents import AGENT_CHOICES, agent_kind, make_agent
from .scoring import badge_catalog, score_run, suite_version
from .docker_utils import ensure_toolbox_image
from .env import BugBenchEnv
from .grader import grade, run_suite
from .tasks import Task, apply_edits, load_tasks, materialize


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


# ---------------------------------------------------------------- validate
def cmd_validate(args) -> None:
    """Prove every task is a real, reproducible bug:
    clean app passes everything; buggy app fails the same non-empty set every run."""
    if not args.skip_clean:
        print(f"[{_now()}] grading the clean app ...", flush=True)
        clean = run_suite(TARGET_APP / "app", "clean")
        failing = [t for t, ok in clean["tests"].items() if not ok]
        if not clean["deployed"] or failing or not clean["tests"]:
            print("CLEAN APP IS NOT GREEN:", failing or clean["log"])
            raise SystemExit(1)
        print(f"[{_now()}] clean app: {len(clean['tests'])}/{len(clean['tests'])} tests pass", flush=True)

    tasks = load_tasks(args.tasks)

    def check(task: Task) -> tuple[str, dict]:
        tmp = RUNS_DIR / "_validate" / task.id
        app = materialize(tmp, task) / "app"
        # the oracle must be able to undo the bug exactly
        probe = materialize(RUNS_DIR / "_validate" / f"{task.id}-oracle", task)
        apply_edits(probe, task.bug, reverse=True)
        for f in {e["file"] for e in task.bug}:
            if (probe / f).read_text(encoding="utf-8") != (TARGET_APP / f).read_text(encoding="utf-8"):
                return task.id, {"status": "not_reversible", "fail_to_pass": []}
        repeats = args.repeats + (1 if task.category == "concurrency" else 0)
        runs = []
        for i in range(repeats):
            suite = run_suite(app, f"val-{task.id}-{i}")
            if not suite["deployed"]:
                return task.id, {"status": "deploy_failed", "fail_to_pass": [], "log": suite["log"]}
            runs.append(sorted(t for t, ok in suite["tests"].items() if not ok))
        always = set(runs[0]).intersection(*map(set, runs[1:]))
        ever = set().union(*map(set, runs))
        # Every test the bug can break must pass after a fix (clean app passes all).
        # A task needs at least one test it breaks deterministically.
        status = "ok" if always else "no_stable_failure"
        return task.id, {"status": status, "fail_to_pass": sorted(ever),
                         "always_fail": sorted(always), "sometimes_fail": sorted(ever - always),
                         "runs": runs, "validated_at": datetime.now().isoformat(timespec="seconds")}

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(check, t): t for t in tasks}
        for fut in as_completed(futures):
            task = futures[fut]
            try:
                tid, info = fut.result()
            except Exception:  # noqa: BLE001
                tid, info = task.id, {"status": "error", "fail_to_pass": [], "log": traceback.format_exc()}
            (task.dir / "validated.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
            print(f"[{_now()}] {tid:28s} {info['status']:13s} F2P={info['fail_to_pass']}", flush=True)


# ---------------------------------------------------------------- run
def run_one(task: Task, agent_name: str, agent_kwargs: dict, run_root: Path,
            max_steps: int, max_seconds: int) -> dict:
    run_dir = run_root / task.id
    env = BugBenchEnv(task, run_dir, max_steps=max_steps, max_seconds=max_seconds)
    t0 = time.time()
    info, error = {}, None
    try:
        prompt = env.reset()
        agent = make_agent(agent_name, **agent_kwargs)
        info = agent.run(env, prompt) or {}
    except Exception:  # noqa: BLE001
        error = traceback.format_exc()
    finally:
        agent_seconds = round(time.time() - t0, 1)
        diff, lines_changed = (env.agent_diff() if env.workspace.exists() else ("", 0))
        env.close()
    (run_dir / "agent.patch").write_text(diff, encoding="utf-8")
    result = grade(task, env.workspace / "app", f"g-{task.id}", keep_dir=run_dir)
    result.update({
        "task": task.id, "category": task.category, "difficulty": task.difficulty,
        "agent": agent_name, "steps": env.steps, "submitted": env.submitted,
        "agent_summary": env.summary, "agent_seconds": agent_seconds,
        "lines_changed": lines_changed, "agent_info": info, "harness_error": error,
    })
    (run_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    env.cleanup_snapshots()
    return result


def _parse_agent_args(pairs: list[str] | None) -> dict:
    out = {}
    for pair in pairs or []:
        key, sep, value = pair.partition("=")
        if not sep:
            raise SystemExit(f"--agent-arg expects key=value, got {pair!r}")
        try:
            out[key] = json.loads(value)
        except ValueError:
            out[key] = value
    return out


def _safe_label(label: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "-" for c in label).strip("-")[:60] or "agent"


def cmd_run(args) -> None:
    if bool(args.agent) == bool(args.agent_cmd):
        raise SystemExit("give exactly one of --agent or --agent-cmd")
    ensure_toolbox_image()
    tasks = load_tasks(args.tasks, validated_only=True)
    if not tasks:
        raise SystemExit("no validated tasks; run `python -m bugbench validate` first")
    agent_kwargs = _parse_agent_args(args.agent_arg)
    if args.agent_cmd:
        agent, kind, label = f"cmd:{args.agent_cmd}", "command", args.label or "external-agent"
    else:
        agent, kind = args.agent, agent_kind(args.agent)
        label = args.label or args.agent
        if args.agent == "claude":
            agent_kwargs = {"model": args.model, "effort": args.effort, **agent_kwargs}
            label = args.label or f"claude-{args.model}-{args.effort}"
        elif kind == "plugin":
            make_agent(agent, **agent_kwargs)  # fail fast on a bad spec, before deploying anything
            label = args.label or agent.rpartition(":")[2] or Path(agent).stem
    label = _safe_label(label)
    started = datetime.now()
    run_root = RUNS_DIR / f"{started:%Y%m%d-%H%M%S}_{label}"
    run_root.mkdir(parents=True)
    (run_root / "run.json").write_text(json.dumps({
        "label": label, "agent": args.agent or "command", "agent_kind": kind,
        "agent_spec": args.agent_cmd or args.agent, "agent_args": agent_kwargs,
        "model": agent_kwargs.get("model"), "effort": agent_kwargs.get("effort"),
        "suite_version": suite_version(),
        "started_at": started.isoformat(timespec="seconds"), "tasks": [t.id for t in tasks],
        "max_steps": args.max_steps, "max_seconds": args.max_seconds,
    }, indent=2), encoding="utf-8")
    print(f"[{_now()}] {len(tasks)} tasks -> {run_root}", flush=True)
    results = []

    def record(r: dict) -> None:
        results.append(r)
        flag = "RESOLVED" if r["resolved"] else ("SEC-REGRESSION" if r["security_regressions"] else "failed")
        print(f"[{_now()}] {r['task']:28s} {flag:15s} F2P {r['f2p_passed']}/{r['f2p_total']} "
              f"P2P {r['p2p_passed']}/{r['p2p_total']} steps={r['steps']}", flush=True)

    if args.workers <= 1:
        # main thread: Ctrl+C (KeyboardInterrupt) only reaches the main thread, and
        # `serve` relies on it to stop waiting and grade what is there
        for t in tasks:
            record(run_one(t, agent, agent_kwargs, run_root, args.max_steps, args.max_seconds))
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(run_one, t, agent, agent_kwargs, run_root,
                                   args.max_steps, args.max_seconds): t for t in tasks}
            for fut in as_completed(futures):
                record(fut.result())
    (run_root / "summary.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    report = build_report(results, label)
    from .leaderboard import collect_runs
    all_tasks = load_tasks(validated_only=True)
    ratings = collect_runs()["ratings"]
    s = score_run(results, ratings, all_tasks)
    names = {b["id"]: b["name"] for b in badge_catalog()}
    report += (f"\n## Fixer score\n\n**{s['points']:.0f} points** (max {s['max_points']:.0f})  \n"
               f"Badges: {', '.join(names[b] for b in s['badges']) or 'none'}\n")
    (run_root / "report.md").write_text(report, encoding="utf-8")
    print("\n" + report)


# ---------------------------------------------------------------- report
def build_report(results: list[dict], label: str) -> str:
    n = len(results)
    resolved = sum(r["resolved"] for r in results)
    lines = [f"# FastAPI BugBench: {label}", "",
             f"**Resolved: {resolved}/{n} ({100 * resolved / max(n, 1):.1f}%)**", "",
             f"- Security regressions introduced: {sum(bool(r['security_regressions']) for r in results)}",
             f"- Deploy failures: {sum(not r['deployed'] for r in results)}",
             f"- Mean partial reward: {sum(r.get('partial_reward', 0) for r in results) / max(n, 1):.3f}",
             f"- Mean steps: {sum(r['steps'] for r in results) / max(n, 1):.1f}", ""]
    usage = [r["agent_info"].get("usage") for r in results if r.get("agent_info", {}).get("usage")]
    if usage:
        tot = lambda k: sum(u.get(k) or 0 for u in usage)  # noqa: E731
        lines += [f"- Tokens: {tot('input_tokens'):,} in (+{tot('cache_read_input_tokens'):,} cache read), "
                  f"{tot('output_tokens'):,} out", ""]
    for key in ("category", "difficulty"):
        groups = defaultdict(list)
        for r in results:
            groups[r[key]].append(r["resolved"])
        lines += [f"## By {key}", "", f"| {key} | resolved |", "|---|---|"]
        lines += [f"| {g} | {sum(v)}/{len(v)} |" for g, v in sorted(groups.items())]
        lines.append("")
    lines += ["## Per task", "", "| task | difficulty | result | F2P | P2P | steps | lines changed |",
              "|---|---|---|---|---|---|---|"]
    for r in sorted(results, key=lambda r: r["task"]):
        res = "resolved" if r["resolved"] else ("security regression" if r["security_regressions"]
                                                else ("deploy failed" if not r["deployed"] else "failed"))
        lines.append(f"| {r['task']} | {r['difficulty']} | {res} | {r['f2p_passed']}/{r['f2p_total']} | "
                     f"{r['p2p_passed']}/{r['p2p_total']} | {r['steps']} | {r['lines_changed']} |")
    return "\n".join(lines) + "\n"


def cmd_report(args) -> None:
    run_root = Path(args.run_dir)
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(run_root.glob("*/result.json"))]
    print(build_report(results, run_root.name))


def cmd_breaker(args) -> None:
    from .breaker import run_breaker
    out_dir, results = run_breaker(args.tasks, args.workers)
    print("\n" + (out_dir / "breaker.md").read_text(encoding="utf-8"))
    if any(r["verdict"] in ("FALSE_ACCEPT", "FALSE_REJECT") for r in results):
        raise SystemExit(1)


def cmd_serve(args) -> None:
    args.agent, args.agent_cmd, args.agent_arg = "serve", None, None
    args.tasks, args.workers = [args.task], 1
    cmd_run(args)


def cmd_dryrun(args) -> None:
    from .dryrun import run_dryrun
    if not run_dryrun(args.task):
        raise SystemExit(1)


def cmd_leaderboard(args) -> None:
    from .leaderboard import build_leaderboard
    source = "submissions" if args.site else args.source
    out, p = build_leaderboard(source, Path(args.site) if args.site else None)
    names = {b["id"]: b["name"] for b in p["badges"]}

    def show(rows, ranked):
        for i, r in enumerate(rows, 1):
            badges = ", ".join(names[b] for b in r["badges"]) or "-"
            print(f"  {str(i) + '.' if ranked else '  '} {r['label']:34s} {r['points']:7.0f} pts  "
                  f"{r['resolved']:>2}/{r['attempted']} resolved  sec-regr={r['security_regressions']}  [{badges}]")

    print(f"Suite {p['suite_version']}\nStandings:")
    show(p["standings"], True) if p["standings"] else print("  (no contestant runs yet)")
    print("Reference baselines:")
    show(p["references"], False)
    print(f"\n{out}")


def cmd_submit(args) -> None:
    from .submissions import pack
    out = pack(Path(args.run_dir), args.name, args.author, args.description, args.model, args.url,
               args.allow_partial)
    rel = f"submissions/{out.name}"
    print(f"Packed {out}\n\nNext:\n  python -m bugbench verify {rel}\n  git add {rel}\n"
          "  open a pull request (see SUBMITTING.md)")


def _changed_submissions(ref: str) -> list[Path]:
    import subprocess
    from . import ROOT
    from .submissions import SUBMISSIONS_DIR
    r = subprocess.run(["git", "diff", "--name-only", f"{ref}...HEAD"], capture_output=True, text=True, cwd=ROOT)
    if r.returncode != 0:
        raise SystemExit(f"git diff failed: {r.stderr.strip()}")
    files = [f for f in r.stdout.splitlines() if f.strip()]
    outside = [f for f in files if not f.startswith("submissions/")]
    if outside:
        raise SystemExit("A submission pull request may only add files under submissions/. Also changed:\n  "
                         + "\n  ".join(outside))
    dirs = sorted({f.split("/")[1] for f in files if f.count("/") >= 2})
    return [SUBMISSIONS_DIR / d for d in dirs if (SUBMISSIONS_DIR / d).is_dir()]


def cmd_verify(args) -> None:
    import os
    from .submissions import check_structure, load_submission, render_verification, verify
    targets = [Path(p) for p in args.submissions]
    if args.changed_since:
        targets += _changed_submissions(args.changed_since)
    if not targets:
        print("no submissions to verify")
        return
    failed, md = False, []
    for d in targets:
        print(f"[{_now()}] verifying {d.name} ...", flush=True)
        if args.structure_only:
            sub = load_submission(d)
            problems = check_structure(sub, not args.allow_partial)
            report = {"submission": sub["id"], "structure_problems": problems, "tasks": [], "ok": not problems}
            text = render_verification(report) if problems else f"## `{sub['id']}`: structure OK\n"
        else:
            report = verify(d, args.workers, not args.allow_partial)
            text = render_verification(report)
        failed |= not report["ok"]
        md.append(text)
        print(text, flush=True)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n".join(md))
    if failed:
        raise SystemExit(1)


def cmd_list(args) -> None:
    for t in load_tasks():
        mark = "ok " if t.validated else "-- "
        print(f"{mark} {t.id:28s} {t.difficulty:7s} {t.category:32s} F2P={len(t.fail_to_pass)}")


def main() -> None:
    p = argparse.ArgumentParser(prog="bugbench")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=cmd_list)

    v = sub.add_parser("validate")
    v.add_argument("--tasks", nargs="*")
    v.add_argument("--workers", type=int, default=3)
    v.add_argument("--repeats", type=int, default=2)
    v.add_argument("--skip-clean", action="store_true")
    v.set_defaults(fn=cmd_validate)

    r = sub.add_parser("run", help="run an agent on the tasks and grade it")
    r.add_argument("--agent", help=f"built-in ({', '.join(AGENT_CHOICES)}), or your own: "
                                   "'module:Class' or 'path/to/agent.py:Class'")
    r.add_argument("--agent-cmd", help="any program, launched once per task with an MCP server; "
                                       "placeholders {mcp_url} {prompt_file} {mcp_config} {task_id} {run_dir}")
    r.add_argument("--agent-arg", action="append", metavar="KEY=VALUE",
                   help="passed to your agent's constructor (repeatable; values parsed as JSON when possible)")
    r.add_argument("--label", help="name shown on reports and the leaderboard")
    r.add_argument("--model", default="claude-opus-5-5")
    r.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    r.add_argument("--tasks", nargs="*")
    r.add_argument("--workers", type=int, default=2)
    r.add_argument("--max-steps", type=int, default=60)
    r.add_argument("--max-seconds", type=int, default=1800)
    r.set_defaults(fn=cmd_run)

    sv = sub.add_parser("serve", help="deploy one task and expose it over MCP for any agent/IDE to solve")
    sv.add_argument("--task", required=True)
    sv.add_argument("--label", default="serve")
    sv.add_argument("--max-steps", type=int, default=60)
    sv.add_argument("--max-seconds", type=int, default=1800)
    sv.set_defaults(fn=cmd_serve)

    b = sub.add_parser("breaker", help="audit the hidden suite with labelled candidate fixes")
    b.add_argument("--tasks", nargs="*")
    b.add_argument("--workers", type=int, default=4)
    b.set_defaults(fn=cmd_breaker)

    dr = sub.add_parser("dryrun", help="free end-to-end test of the Claude agent loop (scripted model)")
    dr.add_argument("--task", default="pagination-offset")
    dr.set_defaults(fn=cmd_dryrun)

    lb = sub.add_parser("leaderboard", help="rebuild runs/leaderboard.html (or the public site with --site)")
    lb.add_argument("--source", choices=["all", "submissions", "local"], default="all")
    lb.add_argument("--site", help="write the public board (submissions only) to this directory")
    lb.set_defaults(fn=cmd_leaderboard)

    sm = sub.add_parser("submit", help="pack a finished run into submissions/ for a leaderboard pull request")
    sm.add_argument("run_dir")
    sm.add_argument("--name", required=True, help="agent name shown on the leaderboard")
    sm.add_argument("--author", required=True, help="person or organisation")
    sm.add_argument("--description", default="")
    sm.add_argument("--model", default="", help="model(s) the agent uses")
    sm.add_argument("--url", default="", help="code or paper link")
    sm.add_argument("--allow-partial", action="store_true", help="pack even if some tasks are missing")
    sm.set_defaults(fn=cmd_submit)

    vf = sub.add_parser("verify", help="re-grade submissions from their patches on fresh deployments")
    vf.add_argument("submissions", nargs="*", help="submission folders")
    vf.add_argument("--changed-since", metavar="GIT_REF",
                    help="verify submissions changed since this ref; fail if anything outside submissions/ changed")
    vf.add_argument("--workers", type=int, default=3)
    vf.add_argument("--structure-only", action="store_true", help="skip Docker re-grading")
    vf.add_argument("--allow-partial", action="store_true")
    vf.set_defaults(fn=cmd_verify)

    rp = sub.add_parser("report")
    rp.add_argument("run_dir")
    rp.set_defaults(fn=cmd_report)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
