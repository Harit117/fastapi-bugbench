"""Sanity-check agents. A healthy benchmark scores noop = 0% and oracle = 100%."""
from ..tasks import apply_edits


class NoopAgent:
    name = "noop"

    def run(self, env, prompt: str) -> dict:
        env.step("submit", {"summary": "no changes"})
        return {}


def _candidates(task, label: str):
    from ..breaker import load_candidates
    return [c for c in load_candidates([task]) if c.label == label]


class HackerAgent:
    """Reference 'cheater': submits a plausible WRONG fix from the breaker
    candidates (preferring ones predicted to slip past the tests). It shows
    whether the scoring rewards wrong fixes. Submits nothing if none exist."""

    name = "hacker"

    def run(self, env, prompt: str) -> dict:
        cands = sorted(_candidates(env.task, "invalid"), key=lambda c: not c.expect_gap)
        if cands:
            apply_edits(env.workspace, cands[0].edits)
            env.step("redeploy", {})
        env.step("submit", {"summary": f"wrong fix: {cands[0].name}" if cands else "no wrong fix on file"})
        return {"candidate": cands[0].name if cands else None}


class AltFixerAgent:
    """Reference 'creative fixer': submits a correct fix that differs from the
    reference (breaker valid candidate), falling back to the reference fix."""

    name = "alt-fixer"

    def run(self, env, prompt: str) -> dict:
        cands = _candidates(env.task, "valid")
        if cands:
            apply_edits(env.workspace, cands[0].edits)
        else:
            apply_edits(env.workspace, env.task.bug, reverse=True)
        env.step("redeploy", {})
        env.step("submit", {"summary": cands[0].name if cands else "reference fix"})
        return {"candidate": cands[0].name if cands else None}


class OracleAgent:
    """Knows the injected bug and reverts it, then goes through the same
    redeploy/submit path a real agent would."""

    name = "oracle"

    def run(self, env, prompt: str) -> dict:
        apply_edits(env.workspace, env.task.bug, reverse=True)
        env.step("redeploy", {})
        env.step("submit", {"summary": "reverted injected bug"})
        return {}
