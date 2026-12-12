"""Make and apply unified diffs of app/ without needing git or patch(1).

Diffs are what a submission ships: CI rebuilds each agent's code by applying
its patch to the buggy app, then grades it on a fresh deployment.
"""
import difflib
import re
from pathlib import Path

NO_EOL = "\\ No newline at end of file\n"
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class PatchError(Exception):
    pass


def make_diff(before: Path, after: Path, sub: str = "app") -> tuple[str, int]:
    """Unified diff of <before>/<sub> vs <after>/<sub> (.py files). Returns (diff, changed lines)."""
    b_root, a_root = Path(before) / sub, Path(after) / sub
    files = sorted({p.relative_to(b_root) for p in b_root.rglob("*.py")} |
                   {p.relative_to(a_root) for p in a_root.rglob("*.py")})
    out, changed = [], 0
    for rel in files:
        old = (b_root / rel).read_text(encoding="utf-8").splitlines(True) if (b_root / rel).exists() else []
        new = (a_root / rel).read_text(encoding="utf-8").splitlines(True) if (a_root / rel).exists() else []
        name = f"{sub}/{rel.as_posix()}"
        for line in difflib.unified_diff(old, new, f"a/{name}", f"b/{name}"):
            if line[:1] in "+-" and line[:3] not in ("+++", "---"):
                changed += 1
            out.append(line if line.endswith("\n") else line + "\n" + NO_EOL)
    return "".join(out), changed


def count_changed_lines(diff: str) -> int:
    """Added + removed lines, counted the same way make_diff counts them."""
    return sum(1 for line in diff.splitlines()
               if line[:1] in "+-" and line[:3] not in ("+++", "---"))


def _parse(diff: str) -> list[dict]:
    files, cur, hunk = [], None, None
    lines = diff.splitlines(True)
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            src, dst = line[4:].strip().split("\t")[0], lines[i + 1][4:].strip().split("\t")[0]
            cur = {"old": src, "new": dst, "hunks": []}
            files.append(cur)
            hunk = None
            i += 2
            continue
        m = HUNK.match(line)
        if m:
            if cur is None:
                raise PatchError("hunk before file header")
            hunk = {"old_start": int(m.group(1)), "old_len": int(m.group(2) or 1),
                    "new_start": int(m.group(3)), "new_len": int(m.group(4) or 1), "old": [], "new": []}
            cur["hunks"].append(hunk)
        elif line.startswith(NO_EOL[:2]):
            if hunk is None:
                raise PatchError("stray no-newline marker")
            prev = lines[i - 1][:1]
            for side in (("old", "new") if prev == " " else ("old",) if prev == "-" else ("new",)):
                if hunk[side]:
                    hunk[side][-1] = hunk[side][-1].rstrip("\n")
        elif hunk is not None and line[:1] in (" ", "-", "+"):
            body = line[1:]
            if line[0] in " -":
                hunk["old"].append(body)
            if line[0] in " +":
                hunk["new"].append(body)
        elif line.strip() and hunk is not None:
            raise PatchError(f"unexpected line in hunk: {line[:60]!r}")
        i += 1
    return files


def _target(name: str) -> str | None:
    if name == "/dev/null":
        return None
    for prefix in ("a/", "b/"):
        if name.startswith(prefix):
            name = name[len(prefix):]
    return name


def apply_patch(root: Path, diff: str, allowed_prefix: str = "app/") -> list[str]:
    """Apply diff to files under root. Only paths under allowed_prefix may change.
    Hunks must match exactly (no fuzz). Returns the changed paths."""
    root = Path(root).resolve()
    touched = []
    for f in _parse(diff):
        old_name, new_name = _target(f["old"]), _target(f["new"])
        name = new_name or old_name
        for n in (old_name, new_name):
            if n is not None and (not n.startswith(allowed_prefix) or ".." in Path(n).parts):
                raise PatchError(f"patch touches {n!r}; only {allowed_prefix} may change")
        hunks = f["hunks"]
        # difflib writes a/<name> even for created/deleted files; the -0,0 / +0,0 ranges tell
        creates = old_name is None or (hunks and all(h["old_start"] == 0 and h["old_len"] == 0 for h in hunks))
        deletes = new_name is None or (hunks and all(h["new_start"] == 0 and h["new_len"] == 0 for h in hunks))
        path = (root / name).resolve()
        if not path.is_relative_to(root):
            raise PatchError(f"path escapes root: {name}")
        if creates and path.exists():
            raise PatchError(f"{name}: patch creates a file that already exists")
        if not creates and not path.exists():
            raise PatchError(f"{name}: file to patch does not exist")
        src = [] if creates else path.read_text(encoding="utf-8").splitlines(True)
        offset = 0
        for h in f["hunks"]:
            want = max(h["old_start"] - 1, 0) + offset if h["old"] else max(h["old_start"], 0) + offset
            n = len(h["old"])
            if src[want:want + n] != h["old"]:
                hits = [k for k in range(len(src) - n + 1) if src[k:k + n] == h["old"]] if n else []
                if len(hits) != 1:
                    raise PatchError(f"{name}: hunk at line {h['old_start']} does not apply")
                want = hits[0]
            src[want:want + n] = h["new"]
            offset += len(h["new"]) - n
        if deletes:
            if src:
                raise PatchError(f"{name}: delete patch leaves content behind")
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("".join(src), encoding="utf-8", newline="\n")
        touched.append(name)
    return touched
