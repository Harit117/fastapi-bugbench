"""Fixer leaderboard: rebuilds standings from runs/*/ and renders a static page."""
import html
import json
from datetime import datetime
from pathlib import Path

from . import RUNS_DIR
from .scoring import (EFFICIENCY_BONUS, LABEL_POINTS, MIN_ATTEMPTS_FOR_RATING, OUTAGE_PENALTY,
                      PRECISION_BONUS, REFERENCE_AGENTS, SECURITY_PENALTY, badge_catalog,
                      difficulty_ratings, score_run, suite_version)
from .tasks import load_tasks


def _local_runs(version: str) -> tuple[list[dict], int]:
    runs, stale = [], 0
    for d in sorted(RUNS_DIR.iterdir()) if RUNS_DIR.exists() else []:
        meta_f, summ_f = d / "run.json", d / "summary.json"
        if not (meta_f.exists() and summ_f.exists()):
            continue
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        if meta.get("suite_version") != version:
            stale += 1
            continue
        if meta.get("agent") == "serve":
            continue  # interactive sessions are not runs of a named agent
        meta["source"] = "local"
        runs.append({"id": d.name, "meta": meta,
                     "results": json.loads(summ_f.read_text(encoding="utf-8"))})
    return runs, stale


def _submitted_runs(version: str) -> tuple[list[dict], int]:
    from .submissions import SUBMISSIONS_DIR, load_submission
    runs, stale = [], 0
    for d in sorted(SUBMISSIONS_DIR.iterdir()) if SUBMISSIONS_DIR.exists() else []:
        if not (d / "metadata.yaml").exists():
            continue
        sub = load_submission(d)
        m = sub["meta"]
        if m.get("suite_version") != version:
            stale += 1
            continue
        meta = {"label": m["name"], "agent": m.get("agent"), "source": "submission",
                "reference": bool(m.get("reference")), "author": m.get("author", ""),
                "model": m.get("model", ""), "url": m.get("url", ""), "description": m.get("description", "")}
        runs.append({"id": sub["id"], "meta": meta, "results": sub["results"]})
    return runs, stale


def collect_runs(source: str = "all") -> dict:
    """source: 'all' (submissions + local runs), 'submissions' (public board) or 'local'."""
    version = suite_version()
    tasks = load_tasks(validated_only=True)
    runs, stale = [], 0
    if source in ("all", "submissions"):
        r, s = _submitted_runs(version)
        runs, stale = runs + r, stale + s
    if source in ("all", "local"):
        r, s = _local_runs(version)
        runs, stale = runs + r, stale + s
    real = [r for run in runs if not _is_reference(run["meta"]) for r in run["results"]]
    ratings = difficulty_ratings(tasks, real)
    for run in runs:
        run["score"] = score_run(run["results"], ratings, tasks)
    return {"suite_version": version, "tasks": tasks, "runs": runs, "ratings": ratings,
            "stale_runs": stale, "source": source}


def _is_reference(meta: dict) -> bool:
    return bool(meta.get("reference")) or meta.get("agent") in REFERENCE_AGENTS


def standings(data: dict) -> tuple[list[dict], list[dict]]:
    """Contestants ranked by their best run; references shown by their latest run."""
    groups: dict[str, list[dict]] = {}
    for run in data["runs"]:
        groups.setdefault(run["meta"]["label"], []).append(run)
    contestants, references = [], []
    for label, rs in groups.items():
        is_ref = _is_reference(rs[0]["meta"])
        best = max(rs, key=lambda r: (r["score"]["points"], r["id"])) if not is_ref else rs[-1]
        m = best["meta"]
        row = {"label": label, "agent": m.get("agent"), "runs": len(rs), "source": m.get("source", "local"),
               "author": m.get("author", ""), "model": m.get("model") or "", "url": m.get("url", ""),
               "mean_points": round(sum(r["score"]["points"] for r in rs) / len(rs), 1),
               "best_run": best["id"], **best["score"]}
        (references if is_ref else contestants).append(row)
    contestants.sort(key=lambda r: (-r["points"], -r["resolved"], r["label"]))
    references.sort(key=lambda r: -r["points"])
    return contestants, references


# ---------------------------------------------------------------- rendering
CSS = """
:root{--bg:#f7f7f5;--panel:#fff;--ink:#1c1c1a;--muted:#6b6b66;--line:#e4e3de;--accent:#2f5bd3;
--good:#1f8a4c;--good-bg:#e5f4ea;--bad:#b42318;--bad-bg:#fbe9e7;--warn:#a15c00;--warn-bg:#fdf0dc;
--none-bg:#f0efeb;--bar:#dfe6fa}
@media (prefers-color-scheme:dark){:root{--bg:#141413;--panel:#1d1d1b;--ink:#ecebe6;--muted:#9a9993;
--line:#2e2e2b;--accent:#7f9cf5;--good:#5cc98a;--good-bg:#173323;--bad:#f2867a;--bad-bg:#3a1d19;
--warn:#f0b35a;--warn-bg:#3a2a12;--none-bg:#252523;--bar:#26304d}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
main{max-width:1100px;margin:0 auto;padding:32px 16px 64px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:36px 0 12px}
.sub{color:var(--muted);font-size:13px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:10px;overflow-x:auto}
table{border-collapse:collapse;width:100%}th,td{padding:10px 12px;text-align:left;
border-bottom:1px solid var(--line);vertical-align:middle;white-space:nowrap}
th{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted);font-weight:600}
tr:last-child td{border-bottom:0}.num{text-align:right;font-variant-numeric:tabular-nums}
.rank{font-weight:700;width:40px}.agent{font-weight:600}
.pts{display:flex;align-items:center;gap:10px;min-width:180px}
.bar{flex:1;height:8px;background:var(--line);border-radius:4px;overflow:hidden}
.bar i{display:block;height:100%;background:var(--accent)}
.chip{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;margin:2px 4px 2px 0;
background:var(--bar);color:var(--ink);border:1px solid var(--line)}
.muted{color:var(--muted)}.empty{padding:20px;color:var(--muted)}
td.badgecell{white-space:normal;min-width:260px;max-width:420px}
.panel{scrollbar-color:var(--line) transparent}
code{background:var(--none-bg);padding:1px 5px;border-radius:4px;font-size:13px}
.cell{display:inline-block;min-width:54px;text-align:center;padding:3px 6px;border-radius:6px;font-size:12px;
font-weight:600}.ok{background:var(--good-bg);color:var(--good)}.fail{background:var(--none-bg);color:var(--muted)}
.sec{background:var(--bad-bg);color:var(--bad)}.down{background:var(--warn-bg);color:var(--warn)}
.legend span{margin-right:14px}.grid td,.grid th{white-space:nowrap}
.task{white-space:normal;min-width:220px}.task small{display:block;color:var(--muted)}
ul.rules{margin:0;padding:16px 16px 16px 36px}ul.rules li{margin:4px 0}
.badges{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px;padding:14px}
.badge{border:1px solid var(--line);border-radius:8px;padding:10px 12px}.badge b{display:block}
"""


def _e(s) -> str:
    return html.escape(str(s))


def _table(rows: list[dict], names: dict, ranked: bool) -> str:
    if not rows:
        return ('<div class="empty">No agents on this suite version yet. See '
                '<code>SUBMITTING.md</code> to put the first one on the board.</div>')
    head = ("<tr>" + ("<th>#</th>" if ranked else "") + "<th>Agent</th><th>Model</th><th>Points</th>"
            "<th class='num'>Resolved</th><th class='num'>Security regressions</th>"
            "<th class='num'>Broken deploys</th><th>Checked</th><th>Badges</th></tr>")
    body = []
    for i, r in enumerate(rows, 1):
        pct = max(0.0, min(100.0, 100 * r["points"] / r["max_points"])) if r["max_points"] else 0
        chips = "".join(f'<span class="chip">{_e(names[b])}</span>' for b in r["badges"]) or '<span class="muted">none</span>'
        body.append(
            "<tr>" + (f'<td class="rank">{i}</td>' if ranked else "")
            + f'<td class="agent">{_agent_cell(r)}</td><td class="muted">{_e(r["model"] or "-")}</td>'
            + f'<td><div class="pts"><b>{r["points"]:.0f}</b><div class="bar"><i style="width:{pct:.1f}%"></i></div></div></td>'
            + f'<td class="num">{r["resolved"]}/{r["attempted"]}</td>'
            + f'<td class="num">{r["security_regressions"]}</td>'
            + f'<td class="num">{r["broken_deploys"]}</td>'
            + f'<td>{_checked(r)}</td><td class="badgecell">{chips}</td></tr>')
    return f"<table>{head}{''.join(body)}</table>"


def _agent_cell(r: dict) -> str:
    name = _e(r["label"])
    if r.get("url", "").startswith(("https://", "http://")):
        name = f'<a href="{_e(r["url"])}" rel="nofollow noopener">{name}</a>'
    by = (f'<small class="muted" style="display:block;font-weight:400">by {_e(r["author"])}</small>'
          if r.get("author") else "")
    return name + by


def _checked(r: dict) -> str:
    if r.get("source") == "submission":
        return '<span class="cell ok" title="CI rebuilt every fix from its patch and re-ran the hidden suite">re-graded</span>'
    return '<span class="cell fail" title="local run on this machine, not submitted">local</span>'


def _grid(data: dict, entries: list[dict]) -> str:
    runs = {r["id"]: r for r in data["runs"]}
    cols = [(e["label"], {t["task"]: t for t in runs[e["best_run"]]["score"]["tasks"]}) for e in entries]
    head = "<tr><th>Task</th><th class='num'>Points</th><th class='num'>Solve rate</th>" + \
           "".join(f"<th>{_e(label)}</th>" for label, _ in cols) + "</tr>"
    body = []
    for t in data["tasks"]:
        rt = data["ratings"][t.id]
        rate = "n/a" if rt["solve_rate"] is None else f"{100 * rt['solve_rate']:.0f}% ({rt['solved']}/{rt['attempts']})"
        cells = []
        for _, by_task in cols:
            s = by_task.get(t.id)
            if s is None:
                cells.append('<td><span class="cell fail">n/a</span></td>')
            elif not s["deployed"]:
                cells.append(f'<td><span class="cell down" title="code did not deploy">down {s["points"]:.0f}</span></td>')
            elif s["security_regression"]:
                cells.append(f'<td><span class="cell sec" title="security regression">sec {s["points"]:.0f}</span></td>')
            elif s["resolved"]:
                cells.append(f'<td><span class="cell ok" title="resolved">+{s["points"]:.0f}</span></td>')
            else:
                cells.append('<td><span class="cell fail" title="not resolved">0</span></td>')
        body.append(f'<tr><td class="task">{_e(t.title)}<small>{_e(t.id)} · {_e(t.category)}</small></td>'
                    f'<td class="num">{rt["points"]}<br><small class="muted">{_e(rt["source"])}</small></td>'
                    f'<td class="num">{rate}</td>{"".join(cells)}</tr>')
    return f'<table class="grid">{head}{"".join(body)}</table>'


def render_html(data: dict) -> str:
    contestants, references = standings(data)
    catalog = badge_catalog()
    names = {b["id"]: b["name"] for b in catalog}
    earners = {b["id"]: [r["label"] for r in contestants if b["id"] in r["badges"]] for b in catalog}
    badges_html = "".join(
        f'<div class="badge"><b>{_e(b["name"])}</b><span class="muted">{_e(b["description"])}</span><br>'
        f'<small>{"Earned by: " + _e(", ".join(earners[b["id"]])) if earners[b["id"]] else "Not earned yet"}</small></div>'
        for b in catalog)
    rules = [
        f"Each task is worth its difficulty points: {LABEL_POINTS['easy']} / {LABEL_POINTS['medium']} / "
        f"{LABEL_POINTS['hard']} for easy / medium / hard until real agents have attempted it "
        f"{MIN_ATTEMPTS_FOR_RATING} times; then 100 to 400 points from its solve rate (harder = more).",
        "Points are earned only for a resolved task: the bug's tests pass and nothing else broke.",
        f"Efficiency bonus: up to +{EFFICIENCY_BONUS:.0%} for finishing in fewer steps.",
        f"Precision bonus: +{PRECISION_BONUS:.0%} when the fix is close to the size of the reference fix.",
        f"Security regression: -{SECURITY_PENALTY:.0%} of the task's points.",
        f"Broken deploy (submitted code does not start): -{OUTAGE_PENALTY:.0%} of the task's points.",
        "Contestants are ranked by their best run. Reference baselines are never ranked.",
        "Only runs on the current suite version count; changing tests, tasks or the app starts a new season.",
    ]
    stale = (f" · {data['stale_runs']} older runs on previous suite versions not counted"
             if data["stale_runs"] else "")
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>BugBench Leaderboard</title>
<style>{CSS}</style></head><body><main>
<h1>FastAPI BugBench: Fixer leaderboard</h1>
<div class="sub">Suite version <code>{_e(data['suite_version'])}</code> · {len(data['tasks'])} tasks ·
updated {datetime.now():%d %b %Y %H:%M}{_e(stale)}</div>
<div class="sub" style="margin-top:8px">Agents fix real bugs in a live FastAPI + Postgres + Redis
deployment from symptom-only issue reports; a hidden end-to-end suite, including security probes,
grades every fix on a fresh deployment. <b>re-graded</b> entries were rebuilt from their patches and
re-graded by CI; <b>local</b> entries are runs on this machine.</div>
<h2>Standings</h2><div class="panel">{_table(contestants, names, True)}</div>
<h2>Reference baselines</h2>
<div class="sub" style="margin-bottom:10px">Scripted players that calibrate the scoring:
noop changes nothing, oracle applies the answer key, hacker submits known wrong fixes,
alt-fixer submits correct fixes that differ from the answer key.</div>
<div class="panel">{_table(references, names, False)}</div>
<h2>Task by task</h2>
<div class="sub legend" style="margin-bottom:10px"><span><span class="cell ok">+pts</span> resolved</span>
<span><span class="cell fail">0</span> not resolved</span><span><span class="cell sec">sec</span> security regression</span>
<span><span class="cell down">down</span> broken deploy</span></div>
<div class="panel">{_grid(data, contestants + references)}</div>
<h2>Badges</h2><div class="panel"><div class="badges">{badges_html}</div></div>
<h2>Scoring rules</h2><div class="panel"><ul class="rules">{"".join(f"<li>{_e(r)}</li>" for r in rules)}</ul></div>
</main></body></html>"""


def build_leaderboard(source: str = "all", out_dir: Path | None = None) -> tuple[Path, dict]:
    """source='submissions' + out_dir builds the public site (index.html + leaderboard.json)."""
    data = collect_runs(source)
    contestants, references = standings(data)
    out_dir = Path(out_dir) if out_dir else RUNS_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / ("index.html" if out_dir != RUNS_DIR else "leaderboard.html")
    out.write_text(render_html(data), encoding="utf-8")
    payload = {"suite_version": data["suite_version"], "source": source,
               "generated_at": datetime.now().isoformat(timespec="seconds"),
               "standings": contestants, "references": references,
               "ratings": data["ratings"], "badges": badge_catalog()}
    (out_dir / "leaderboard.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return out, payload
