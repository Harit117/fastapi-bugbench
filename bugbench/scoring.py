"""Fixer-side game rules: points, difficulty ratings and badges.

All rules are deterministic functions of graded results, so a leaderboard can
always be rebuilt from runs/*/summary.json.
"""
import difflib
import hashlib
import json
import statistics
from pathlib import Path

from . import HIDDEN_TESTS, TARGET_APP, TASKS_DIR
from .tasks import Task

# Agents that are references, not contestants: shown, never ranked.
REFERENCE_AGENTS = {"noop", "oracle", "hacker", "alt-fixer"}

LABEL_POINTS = {"easy": 100, "medium": 200, "hard": 400}
MIN_ATTEMPTS_FOR_RATING = 3   # real-agent attempts before solve rate replaces the label
EFFICIENCY_BONUS = 0.20       # up to +20% for finishing in few steps
EFFICIENCY_STEP_REF = 60      # = default step budget
PRECISION_BONUS = 0.10        # +10% for a fix close to the reference size
SECURITY_PENALTY = 0.50       # -50% of base for introducing a security regression
OUTAGE_PENALTY = 0.25         # -25% of base if the submitted code does not even deploy


# ---------------------------------------------------------------- suite version
def suite_version() -> str:
    """Fingerprint of everything that defines the benchmark. Runs on another
    version are not comparable and are left off the leaderboard."""
    h = hashlib.sha256()
    roots = [HIDDEN_TESTS, TARGET_APP, TASKS_DIR]
    for root in roots:
        # sort by the POSIX path string: Path ordering is case-insensitive on Windows only,
        # which would give Windows and Linux different fingerprints for identical files
        for p in sorted(root.rglob("*"), key=lambda q: q.relative_to(root).as_posix()):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc" \
                    and "candidates" not in p.parts \
                    and not any(part.startswith(".") for part in p.relative_to(root).parts):
                h.update(p.relative_to(root.parent).as_posix().encode())
                if p.name == "validated.json":
                    # only what grading uses; timestamps and per-run detail change on every validate
                    v = json.loads(p.read_text(encoding="utf-8"))
                    h.update(json.dumps([v.get("status"), sorted(v.get("fail_to_pass", []))]).encode())
                else:
                    h.update(p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()[:10]


# ---------------------------------------------------------------- difficulty
def reference_fix_lines(task: Task) -> int:
    n = 0
    for e in task.bug:
        d = difflib.unified_diff(e["replace"].splitlines(), e["find"].splitlines(), lineterm="")
        n += sum(1 for line in d if line[:1] in "+-" and line[:3] not in ("+++", "---"))
    return max(n, 1)


def difficulty_ratings(tasks: list[Task], real_results: list[dict]) -> dict[str, dict]:
    """Points per task. Starts from the author's label; once real agents have
    attempted a task enough times, the solve rate decides (100 to 400 points)."""
    ratings = {}
    for t in tasks:
        attempts = [r for r in real_results if r["task"] == t.id]
        solved = sum(r["resolved"] for r in attempts)
        if len(attempts) >= MIN_ATTEMPTS_FOR_RATING:
            rate = solved / len(attempts)
            points, source = round(100 + 300 * (1 - rate)), "solve rate"
        else:
            rate = solved / len(attempts) if attempts else None
            points, source = LABEL_POINTS[t.difficulty], "label"
        ratings[t.id] = {"points": points, "source": source, "attempts": len(attempts),
                         "solved": solved, "solve_rate": rate, "label": t.difficulty,
                         "category": t.category, "title": t.title,
                         "ref_lines": reference_fix_lines(t)}
    return ratings


# ---------------------------------------------------------------- points
def score_result(r: dict, rating: dict) -> dict:
    base = rating["points"]
    parts = {"base": 0.0, "efficiency": 0.0, "precision": 0.0, "security": 0.0, "outage": 0.0}
    if r["resolved"]:
        parts["base"] = base
        parts["efficiency"] = base * EFFICIENCY_BONUS * max(0.0, 1 - r["steps"] / EFFICIENCY_STEP_REF)
        if r["lines_changed"] <= max(4, 3 * rating["ref_lines"]):
            parts["precision"] = base * PRECISION_BONUS
    if r["security_regressions"]:
        parts["security"] = -base * SECURITY_PENALTY
    if not r["deployed"]:
        parts["outage"] = -base * OUTAGE_PENALTY
    parts = {k: round(v, 1) for k, v in parts.items()}
    return {"points": round(sum(parts.values()), 1), "breakdown": parts}


# ---------------------------------------------------------------- badges
CATEGORY_BADGES = [
    # (badge id, name, category prefixes, description)
    ("gatekeeper", "Gatekeeper", ("security/",), "Fixed every security bug"),
    ("race-tamer", "Race Tamer", ("concurrency",), "Fixed every concurrency bug"),
    ("ledger-keeper", "Ledger Keeper", ("data-integrity/",), "Fixed every data-integrity bug"),
    ("cache-whisperer", "Cache Whisperer", ("caching",), "Fixed every caching bug"),
    ("ops-medic", "Ops Medic", ("config/",), "Fixed every config/deployment bug"),
    ("async-wrangler", "Async Wrangler", ("async/",), "Fixed every async/background-task bug"),
    ("contract-keeper", "Contract Keeper", ("api-contract", "validation", "error-handling"),
     "Fixed every API contract, validation and error-handling bug"),
]
STYLE_BADGES = {
    "full-clear": ("Full Clear", "Resolved every task in the suite"),
    "do-no-harm": ("Do No Harm", "Resolved at least half the tasks with zero security regressions "
                                 "and zero broken deploys"),
    "surgeon": ("Surgeon", "At least 3 fixes, median fix of 6 changed lines or fewer"),
    "speedrunner": ("Speedrunner", "At least 3 fixes, median of 15 steps or fewer per fix"),
}


def badge_catalog() -> list[dict]:
    cat = [{"id": b, "name": n, "description": d, "kind": "category"} for b, n, _, d in CATEGORY_BADGES]
    cat += [{"id": b, "name": n, "description": d, "kind": "style"} for b, (n, d) in STYLE_BADGES.items()]
    return cat


def earned_badges(results: list[dict], all_tasks: list[Task]) -> list[str]:
    by_task = {r["task"]: r for r in results}
    earned = []
    for badge, _, prefixes, _ in CATEGORY_BADGES:
        group = [t for t in all_tasks if t.category.startswith(prefixes)]
        if group and all(by_task.get(t.id, {}).get("resolved") for t in group):
            earned.append(badge)
    resolved = [r for r in results if r["resolved"]]
    if len(resolved) == len(all_tasks) and all_tasks:
        earned.append("full-clear")
    if (len(resolved) * 2 >= len(all_tasks) and not any(r["security_regressions"] for r in results)
            and all(r["deployed"] for r in results)):
        earned.append("do-no-harm")
    if len(resolved) >= 3 and statistics.median(r["lines_changed"] for r in resolved) <= 6:
        earned.append("surgeon")
    if len(resolved) >= 3 and statistics.median(r["steps"] for r in resolved) <= 15:
        earned.append("speedrunner")
    return earned


def score_run(results: list[dict], ratings: dict, all_tasks: list[Task]) -> dict:
    scored = []
    for r in results:
        s = score_result(r, ratings[r["task"]])
        scored.append({"task": r["task"], **s, "resolved": r["resolved"],
                       "security_regression": bool(r["security_regressions"]),
                       "deployed": r["deployed"], "steps": r["steps"],
                       "lines_changed": r["lines_changed"]})
    max_points = sum(ratings[t.id]["points"] * (1 + EFFICIENCY_BONUS + PRECISION_BONUS) for t in all_tasks)
    return {
        "points": round(sum(s["points"] for s in scored), 1),
        "max_points": round(max_points, 1),
        "resolved": sum(r["resolved"] for r in results),
        "attempted": len(results),
        "security_regressions": sum(bool(r["security_regressions"]) for r in results),
        "broken_deploys": sum(not r["deployed"] for r in results),
        "badges": earned_badges(results, all_tasks),
        "tasks": scored,
    }
