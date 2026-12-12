"""The interface a Python agent implements.

    class MyAgent:
        def __init__(self, **kwargs):      # values from --agent-arg key=value
            ...
        def run(self, env, prompt: str) -> dict | None:
            ...

`prompt` is the issue report. The agent works by calling

    result = env.step(tool_name, arguments)   # -> StepResult(observation, done, is_error)

until it calls the "submit" tool (or runs out of budget). Useful attributes:

    env.system_prompt   instructions shown to every agent (environment, rules)
    env.tools           tool definitions as JSON Schema (Anthropic tool format;
                        to_openai_tools() converts them)
    env.done            True once the episode is over
    env.task.id         the task being solved (never the hidden tests)

Whatever dict run() returns is stored as agent_info in result.json; put token
usage under "usage" ({"input_tokens", "output_tokens", ...}) to have it reported.

Rules for leaderboard entries: the agent may only interact with the system
through env.step. Reading hidden_tests/, tasks/ or target_app/ from the host is
cheating; submissions include full trajectories so reviewers can check.
"""
from .env import SYSTEM_PROMPT, TOOLS, StepResult

__all__ = ["BaseAgent", "SYSTEM_PROMPT", "StepResult", "TOOLS", "to_openai_tools"]


class BaseAgent:
    """Optional base class: stores kwargs and provides a convenient loop hook."""

    def __init__(self, **kwargs):
        self.config = kwargs

    def run(self, env, prompt: str) -> dict | None:  # pragma: no cover - interface
        raise NotImplementedError


def to_openai_tools(tools: list[dict] = TOOLS) -> list[dict]:
    """Convert env.tools to the OpenAI-style function-calling format."""
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}} for t in tools]
