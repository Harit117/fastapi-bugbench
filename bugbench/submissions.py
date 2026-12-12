"""Leaderboard submissions: pack a run, and re-grade a pack from scratch.

A submission is a folder under submissions/ that holds everything needed to
check the claimed score without trusting the submitter's machine:

  submissions/<YYYYMMDD>_<name>/
    metadata.yaml           who, what agent/model, suite version, run settings
    results.json            per-task outcome as graded locally (slim)
    patches/<task>.patch    the agent's final change to app/, per task
    trajectories/<task>.jsonl.gz   every tool call and observation
    report.md

`verify` rebuilds each task's code from the buggy app + patch, deploys it
fresh, runs the hidden suite and checks the claimed outcome. CI runs it on
every pull request that adds a submission.
"""
import gzip
import json
import re
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import yaml

from . import ROOT
from .grader import grade
from .patches import PatchError, apply_patch, count_changed_lines
from .scoring import REFERENCE_AGENTS, suite_version
from .tasks import load_tasks, materialize

SUBMISSIONS_DIR = ROOT / "submissions"
RESULT_KEYS = ("task", "category", "difficulty", "resolved", "deployed", "f2p_passed", "f2p_total",
               "p2p_passed", "p2p_total", "security_regressions", "broken_tests", "still_failing",
               "partial_reward", "steps", "submitted", "lines_changed", "agent_seconds")
COMPARED = ("resolved", "deployed", "security_regressions")


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:50] or "agent"


# ---------------------------------------------------------------- pack
def pack(run_dir: Path, name: str, author: str, description: str = "", model: str = "",
         url: str = "", allow_partial: bool = False, out_root: Path = SUBMISSIONS_DIR) -> Path:
    run_dir = Path(run_dir)
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    current = suite_version()
    if meta.get("suite_version") != current:
        raise SystemExit(f"run was made on suite {meta.get('suite_version')}, current suite is {current}; "
                         "re-run the agent on the current suite")
    results = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(run_dir.glob("*/result.json"))]
    expected = {t.id for t in load_tasks(validated_only=True)}
    got = {r["task"] for r in results}
    if got != expected and not allow_partial:
        raise SystemExit(f"run is missing tasks {sorted(expected - got)}; leaderboard entries must "
                         "attempt every task (use --allow-partial for a local-only pack)")
    errors = [r["task"] for r in results if r.get("harness_error")]
    if errors:
        raise SystemExit(f"harness errors in {errors}: fix the setup and re-run before submitting")

    out = Path(out_root) / f"{datetime.now():%Y%m%d}_{_slug(name)}"
    if out.exists():
        out = out.with_name(out.name + f"-{datetime.now():%H%M%S}")
    (out / "patches").mkdir(parents=True)
    (out / "trajectories").mkdir()
    for r in results:
        tdir = run_dir / r["task"]
        shutil.copy2(tdir / "agent.patch", out / "patches" / f"{r['task']}.patch")
        traj = tdir / "trajectory.jsonl"
        with open(traj, "rb") as src, gzip.open(out / "trajectories" / f"{r['task']}.jsonl.gz", "wb") as dst:
            shutil.copyfileobj(src, dst)
    slim = [{k: r.get(k) for k in RESULT_KEYS} | {"usage": (r.get("agent_info") or {}).get("usage")}
            for r in results]
    (out / "results.json").write_text(json.dumps(slim, indent=2), encoding="utf-8")
    if (run_dir / "report.md").exists():
        shutil.copy2(run_dir / "report.md", out / "report.md")
    metadata = {
        "name": name, "author": author, "description": description,
        "model": model or meta.get("model") or "", "url": url,
        "agent_kind": meta.get("agent_kind", "builtin"), "agent": meta.get("agent"),
        "reference": meta.get("agent") in REFERENCE_AGENTS,
        "suite_version": current, "run_id": run_dir.name, "run_started_at": meta.get("started_at"),
        "max_steps": meta.get("max_steps"), "max_seconds": meta.get("max_seconds"),
        "tasks": len(results), "resolved": sum(r["resolved"] for r in results),
        "packed_at": datetime.now().isoformat(timespec="seconds"),
    }
    (out / "metadata.yaml").write_text(yaml.safe_dump(metadata, sort_keys=False, allow_unicode=True),
                                       encoding="utf-8")
    return out


def load_submission(sub_dir: Path) -> dict:
    sub_dir = Path(sub_dir)
    meta = yaml.safe_load((sub_dir / "metadata.yaml").read_text(encoding="utf-8"))
    results = json.loads((sub_dir / "results.json").read_text(encoding="utf-8"))
    return {"id": sub_dir.name, "dir": sub_dir, "meta": meta, "results": results}


# ---------------------------------------------------------------- verify
def _trajectory_steps(path: Path) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def check_structure(sub: dict, require_complete: bool = True) -> list[str]:
    """Cheap checks that need no Docker."""
    problems = []
    meta, results, d = sub["meta"], sub["results"], sub["dir"]
    for key in ("name", "author", "suite_version"):
        if not meta.get(key):
            problems.append(f"metadata.yaml: missing {key}")
    if meta.get("suite_version") != suite_version():
        problems.append(f"suite version {meta.get('suite_version')} != current {suite_version()}")
    expected = {t.id for t in load_tasks(validated_only=True)}
    got = [r["task"] for r in results]
    if len(got) != len(set(got)):
        problems.append("results.json lists a task twice")
    if require_complete and set(got) != expected:
        problems.append(f"tasks missing: {sorted(expected - set(got))}, unknown: {sorted(set(got) - expected)}")
    for r in results:
        t = r["task"]
        patch, traj = d / "patches" / f"{t}.patch", d / "trajectories" / f"{t}.jsonl.gz"
        if not patch.exists():
            problems.append(f"{t}: patch missing")
        else:
            # lines_changed earns the precision bonus, so recount it from the patch itself
            real = count_changed_lines(patch.read_text(encoding="utf-8"))
            if real != r.get("lines_changed"):
                problems.append(f"{t}: patch changes {real} lines, results claim {r.get('lines_changed')}")
        if not traj.exists():
            problems.append(f"{t}: trajectory missing")
            continue
        steps = _trajectory_steps(traj)
        if len(steps) != r.get("steps"):
            problems.append(f"{t}: trajectory has {len(steps)} steps, results claim {r.get('steps')}")
        if r.get("submitted") and not any(s.get("tool") == "submit" for s in steps):
            problems.append(f"{t}: claims submitted but trajectory has no submit call")
    allowed = {"metadata.yaml", "results.json", "report.md", "patches", "trajectories"}
    extra = [p.name for p in d.iterdir() if p.name not in allowed]
    if extra:
        problems.append(f"unexpected files in submission: {extra}")
    return problems


def regrade_task(sub: dict, task, attempt: int = 0) -> dict:
    work = Path(tempfile.mkdtemp(prefix="bbverify-"))
    try:
        root = materialize(work / "code", task)
        diff = (sub["dir"] / "patches" / f"{task.id}.patch").read_text(encoding="utf-8")
        try:
            apply_patch(root, diff)
        except PatchError as exc:
            return {"task": task.id, "error": f"patch does not apply: {exc}"}
        return {"task": task.id, **grade(task, root / "app", f"v-{task.id}-{attempt}")}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def verify(sub_dir: Path, workers: int = 3, require_complete: bool = True) -> dict:
    sub = load_submission(sub_dir)
    problems = check_structure(sub, require_complete)
    report = {"submission": sub["id"], "structure_problems": problems, "tasks": [], "ok": False}
    if problems:
        return report
    tasks = {t.id: t for t in load_tasks(validated_only=True)}
    claimed = {r["task"]: r for r in sub["results"]}

    def check(tid: str) -> dict:
        # a mismatch gets one more independent deployment before it counts
        for attempt in range(2):
            g = regrade_task(sub, tasks[tid], attempt)
            if "error" in g:
                return {"task": tid, "match": False, "detail": g["error"]}
            got = {k: (bool(g[k]) if k == "security_regressions" else g[k]) for k in COMPARED}
            want = {k: (bool(claimed[tid].get(k)) if k == "security_regressions" else claimed[tid].get(k))
                    for k in COMPARED}
            if got == want:
                return {"task": tid, "match": True, "resolved": g["resolved"], "attempts": attempt + 1}
        return {"task": tid, "match": False, "detail": f"claimed {want}, re-graded {got}"}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        report["tasks"] = sorted(pool.map(check, claimed), key=lambda r: r["task"])
    report["ok"] = all(t["match"] for t in report["tasks"])
    report["resolved_regraded"] = sum(bool(t.get("resolved")) for t in report["tasks"] if t["match"])
    return report


def render_verification(report: dict) -> str:
    lines = [f"## Verification: `{report['submission']}`", ""]
    if report["structure_problems"]:
        lines += ["**FAILED structure checks:**", ""] + [f"- {p}" for p in report["structure_problems"]]
        return "\n".join(lines) + "\n"
    verdict = ("**PASSED**: every claimed result reproduced" if report["ok"]
               else "**FAILED**: some claimed results did not reproduce")
    lines += [f"{verdict}. Each task was rebuilt from its patch, deployed fresh and graded "
              "with the hidden suite.", "",
              "| task | claimed result reproduced | resolved | detail |", "|---|---|---|---|"]
    for t in report["tasks"]:
        lines.append(f"| {t['task']} | {'yes' if t['match'] else '**NO**'} | "
                     f"{'yes' if t.get('resolved') else 'no'} | {t.get('detail', '')} |")
    return "\n".join(lines) + "\n"
