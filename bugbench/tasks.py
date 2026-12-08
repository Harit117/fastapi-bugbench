import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import TARGET_APP, TASKS_DIR


@dataclass
class Task:
    id: str
    title: str
    category: str
    difficulty: str
    issue: str
    bug: list[dict]
    fail_to_pass: list[str] = field(default_factory=list)
    validated: bool = False

    @property
    def dir(self) -> Path:
        return TASKS_DIR / self.id


def load_task(task_id: str) -> Task:
    d = TASKS_DIR / task_id
    data = yaml.safe_load((d / "task.yaml").read_text(encoding="utf-8"))
    task = Task(**{k: data[k] for k in ("id", "title", "category", "difficulty", "issue", "bug")})
    v = d / "validated.json"
    if v.exists():
        info = json.loads(v.read_text(encoding="utf-8"))
        task.fail_to_pass = info["fail_to_pass"]
        task.validated = info.get("status") == "ok"
    return task


def load_tasks(ids: list[str] | None = None, validated_only: bool = False) -> list[Task]:
    all_ids = sorted(p.name for p in TASKS_DIR.iterdir() if (p / "task.yaml").exists())
    chosen = [i for i in all_ids if not ids or i in ids]
    missing = set(ids or []) - set(all_ids)
    if missing:
        raise SystemExit(f"unknown task ids: {sorted(missing)}")
    tasks = [load_task(i) for i in chosen]
    return [t for t in tasks if t.validated] if validated_only else tasks


def apply_edits(root: Path, edits: list[dict], reverse: bool = False) -> None:
    for e in (reversed(edits) if reverse else edits):
        path = Path(root) / e["file"]
        src = path.read_text(encoding="utf-8")
        old, new = (e["replace"], e["find"]) if reverse else (e["find"], e["replace"])
        if src.count(old) != 1:
            raise ValueError(f"edit for {e['file']} matched {src.count(old)} times (need exactly 1)")
        path.write_text(src.replace(old, new), encoding="utf-8", newline="\n")


def materialize(dest: Path, task: Task | None = None) -> Path:
    """Copy the pristine app to dest and inject the task's bug (if any)."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(TARGET_APP, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    if task is not None:
        apply_edits(dest, task.bug)
    return dest
