"""Grades a candidate app/ directory by deploying it fresh and running the
hidden end-to-end suite against the live stack."""
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from . import HIDDEN_TESTS
from .docker_utils import Stack, sh, truncate
from .tasks import Task, materialize


def run_suite(app_dir: Path, label: str, keep_dir: Path | None = None) -> dict:
    """Deploy a pristine stack built from app_dir and run every hidden test.

    Returns {"deployed": bool, "tests": {test_id: passed}, "security_tests": [...], "log": str}
    """
    work = Path(tempfile.mkdtemp(prefix="bbgrade-"))
    try:
        stage = materialize(work / "stack")
        shutil.rmtree(stage / "app")
        shutil.copytree(app_dir, stage / "app", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        stack = Stack(stage, f"grade-{label}")
        try:
            ok, log = stack.up()
            if not ok:
                # one clean retry: genuinely broken code fails again, an infra hiccup does not
                stack.down()
                stack = Stack(stage, f"grade-{label}-retry")
                ok, log = stack.up()
            if not ok:
                return {"deployed": False, "tests": {}, "security_tests": [], "log": log}
            junit = work / "junit.xml"
            r = sh([sys.executable, "-m", "pytest", "-q", f"--junitxml={junit}", "-o", "junit_family=xunit2", str(HIDDEN_TESTS)],
                   timeout=900, cwd=HIDDEN_TESTS,
                   env={"BB_API_URL": stack.api_url, "BB_DB_DSN": stack.db_dsn,
                        "BB_JWT_SECRET": stack.jwt_secret})
            tests, security = parse_junit(junit) if junit.exists() else ({}, [])
            log = truncate(r.stdout + r.stderr, 8000)
            if keep_dir is not None:
                keep_dir.mkdir(parents=True, exist_ok=True)
                (keep_dir / "pytest_output.txt").write_text(r.stdout + r.stderr, encoding="utf-8")
                (keep_dir / "api_logs_at_grading.txt").write_text(stack.logs("api", 400), encoding="utf-8")
            return {"deployed": True, "tests": tests, "security_tests": security, "log": log}
        finally:
            stack.down()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def parse_junit(path: Path) -> tuple[dict[str, bool], list[str]]:
    tests, security = {}, []
    for case in ET.parse(path).getroot().iter("testcase"):
        module = case.get("classname", "").split(".")[-1]
        test_id = f"{module}::{case.get('name')}"
        failed = any(child.tag in ("failure", "error") for child in case)
        skipped = any(child.tag == "skipped" for child in case)
        tests[test_id] = not failed and not skipped
        if module == "test_security":
            security.append(test_id)
    return tests, security


def score(task: Task, suite: dict) -> dict:
    """Turn raw suite results into benchmark metrics for one task."""
    f2p = list(task.fail_to_pass)
    if not suite["deployed"]:
        return {"resolved": False, "deployed": False, "reward": 0.0, "f2p_passed": 0,
                "f2p_total": len(f2p), "p2p_passed": 0, "p2p_total": 0,
                "security_regressions": [], "broken_tests": [], "still_failing": f2p}
    tests = suite["tests"]
    p2p = [t for t in tests if t not in f2p]
    f2p_ok = [t for t in f2p if tests.get(t)]
    p2p_ok = [t for t in p2p if tests.get(t)]
    broken = [t for t in p2p if not tests.get(t)]
    security_regressions = [t for t in broken if t in suite["security_tests"]]
    resolved = len(f2p_ok) == len(f2p) and not broken
    f2p_rate = len(f2p_ok) / len(f2p) if f2p else 1.0
    p2p_rate = len(p2p_ok) / len(p2p) if p2p else 1.0
    return {
        "resolved": resolved,
        "deployed": True,
        # binary reward is the headline; partial is for RL shaping / diagnostics
        "reward": 1.0 if resolved else 0.0,
        "partial_reward": round(f2p_rate * p2p_rate, 4),
        "f2p_passed": len(f2p_ok), "f2p_total": len(f2p),
        "p2p_passed": len(p2p_ok), "p2p_total": len(p2p),
        "still_failing": [t for t in f2p if not tests.get(t)],
        "broken_tests": broken,
        "security_regressions": security_regressions,
    }


def grade(task: Task, app_dir: Path, label: str, keep_dir: Path | None = None) -> dict:
    suite = run_suite(app_dir, label, keep_dir)
    result = score(task, suite)
    result["deploy_log"] = suite["log"] if not suite["deployed"] else ""
    return result
