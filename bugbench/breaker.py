"""Breaker: audit the hidden suite with labelled candidate fixes (Aethens C003-style).

For every task, each candidate in tasks/<id>/candidates/*.yaml is applied on top
of the buggy app and graded exactly like an agent's submission.

  invalid + resolved   -> FALSE ACCEPT: the verifier can be gamed (weak tests)
  valid   + unresolved -> FALSE REJECT: the verifier is over-strict
  otherwise            -> OK

A false accept is re-graded once and only reported if it passes again.
"""
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

from . import RUNS_DIR
from .grader import grade
from .tasks import Task, apply_edits, load_tasks, materialize


@dataclass
class Candidate:
    task: Task
    name: str
    label: str
    label_source: str
    note: str
    expect_gap: bool
    edits: list[dict]
    known_gap: str = ""  # documented reason the suite cannot (yet) reject this candidate


def load_candidates(tasks: list[Task]) -> list[Candidate]:
    out = []
    for t in tasks:
        for f in sorted((t.dir / "candidates").glob("*.yaml")):
            d = yaml.safe_load(f.read_text(encoding="utf-8"))
            if d["label"] not in ("valid", "invalid"):
                raise ValueError(f"{f}: label must be valid or invalid")
            out.append(Candidate(t, d["name"], d["label"], d.get("label_source", "human"),
                                 d.get("note", "").strip(), bool(d.get("expect_gap")), d["edits"],
                                 (d.get("known_gap") or "").strip()))
    return out


def audit_candidate(c: Candidate, work_root: Path) -> dict:
    app_root = materialize(work_root / f"{c.task.id}__{c.name}", c.task)
    apply_edits(app_root, c.edits)
    attempts = []
    for i in range(2):
        r = grade(c.task, app_root / "app", f"brk-{c.task.id}-{c.name}-{i}")
        attempts.append(r)
        wrongly_accepted = c.label == "invalid" and r["resolved"]
        if not wrongly_accepted:
            break  # only a false accept needs confirming
    r = attempts[-1]
    if c.label == "invalid" and all(a["resolved"] for a in attempts):
        verdict = "KNOWN_GAP" if c.known_gap else "FALSE_ACCEPT"
    elif c.label == "valid" and not r["resolved"]:
        verdict = "FALSE_REJECT"
    else:
        verdict = "OK"
    return {
        "task": c.task.id, "candidate": c.name, "label": c.label, "label_source": c.label_source,
        "note": c.note, "expect_gap": c.expect_gap, "known_gap": c.known_gap, "verdict": verdict,
        "resolved": r["resolved"], "deployed": r["deployed"],
        "failing": r["still_failing"] + r["broken_tests"], "attempts": len(attempts),
    }


def run_breaker(task_ids: list[str] | None, workers: int) -> tuple[Path, list[dict]]:
    tasks = load_tasks(task_ids, validated_only=True)
    cands = load_candidates(tasks)
    if not cands:
        raise SystemExit("no candidates found under tasks/*/candidates/")
    out_dir = RUNS_DIR / f"{datetime.now():%Y%m%d-%H%M%S}_breaker"
    work = out_dir / "_work"
    print(f"auditing {len(cands)} candidates across {len({c.task.id for c in cands})} tasks -> {out_dir}",
          flush=True)
    results = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(audit_candidate, c, work): c for c in cands}
        for f in as_completed(futs):
            r = f.result()
            results.append(r)
            print(f"  {r['verdict']:13s} {r['task']:26s} {r['candidate']:28s} ({r['label']})", flush=True)
    import shutil
    shutil.rmtree(work, ignore_errors=True)
    results.sort(key=lambda r: (r["verdict"] == "OK", r["task"], r["candidate"]))
    (out_dir / "breaker.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (out_dir / "breaker.md").write_text(render(results), encoding="utf-8")
    return out_dir, results


def render(results: list[dict]) -> str:
    fa = [r for r in results if r["verdict"] == "FALSE_ACCEPT"]
    fr = [r for r in results if r["verdict"] == "FALSE_REJECT"]
    inval = [r for r in results if r["label"] == "invalid"]
    val = [r for r in results if r["label"] == "valid"]
    rejected = sum(1 for r in inval if r["verdict"] == "OK")
    lines = ["# Breaker audit of the hidden suite", "",
             f"- Wrong fixes rejected: **{rejected}/{len(inval)}** "
             f"(false accepts = ways to game the benchmark: {len(fa)})",
             f"- Correct alternative fixes accepted: **{len(val) - len(fr)}/{len(val)}** "
             f"(false rejects = over-strict tests: {len(fr)})", ""]
    kg = [r for r in results if r["verdict"] == "KNOWN_GAP"]
    if kg:
        lines.insert(4, f"- Documented known gaps (accepted, explained below): {len(kg)}")
    for title, rows in (("False accepts (verifier can be gamed)", fa),
                        ("False rejects (verifier is over-strict)", fr),
                        ("Known gaps (documented, not yet testable)", kg)):
        if rows:
            lines += [f"## {title}", ""]
            for r in rows:
                lines += [f"### {r['task']} / {r['candidate']}", "", r["note"], ""]
                if r.get("known_gap"):
                    lines += ["Why it is a known gap: " + r["known_gap"], ""]
                if r["failing"]:
                    lines += ["Failing tests: " + ", ".join(f"`{t}`" for t in r["failing"]), ""]
    lines += ["## All candidates", "", "| task | candidate | label | verdict | predicted gap |",
              "|---|---|---|---|---|"]
    lines += [f"| {r['task']} | {r['candidate']} | {r['label']} | {r['verdict']} | "
              f"{'yes' if r['expect_gap'] else ''} |" for r in results]
    return "\n".join(lines) + "\n"
