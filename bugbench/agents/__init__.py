"""Agent registry.

Built-in agents are referred to by name. Anyone else's agent is loaded from a
spec, so it never has to live in this repository:

    --agent mypkg.my_agent:MyAgent        # importable module
    --agent path/to/my_agent.py:MyAgent   # a file on disk
    --agent-cmd "my-cli --mcp {mcp_url}"  # any program, any language (talks MCP)

A Python agent is any class with ``run(env, prompt) -> dict | None``.
See bugbench/agent_api.py for the interface.
"""
import importlib
import importlib.util
import sys
from pathlib import Path

from .baselines import AltFixerAgent, HackerAgent, NoopAgent, OracleAgent

BASELINES = {"noop": NoopAgent, "oracle": OracleAgent, "hacker": HackerAgent, "alt-fixer": AltFixerAgent}
BUILTIN = [*BASELINES, "claude"]
AGENT_CHOICES = BUILTIN  # backwards compatible name


def load_agent_class(spec: str):
    """Resolve 'module:Class' or 'file.py:Class' to a class."""
    if ".py:" in spec:
        target, _, attr = spec.rpartition(":")
    elif spec.endswith(".py"):
        target, attr = spec, "Agent"
    elif ":" in spec:
        target, _, attr = spec.partition(":")
    else:
        raise SystemExit(f"unknown agent {spec!r}: use one of {', '.join(BUILTIN)}, "
                         "or 'module:Class' / 'path/to/file.py:Class'")
    if target.endswith(".py"):
        path = Path(target).resolve()
        if not path.exists():
            raise SystemExit(f"agent file not found: {path}")
        name = f"bugbench_user_agent_{path.stem}"
        mod_spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(mod_spec)
        sys.modules[name] = module
        sys.path.insert(0, str(path.parent))
        mod_spec.loader.exec_module(module)
    else:
        sys.path.insert(0, str(Path.cwd()))
        module = importlib.import_module(target)
    try:
        cls = getattr(module, attr)
    except AttributeError:
        raise SystemExit(f"{target} has no attribute {attr!r}") from None
    if not callable(getattr(cls, "run", None)):
        raise SystemExit(f"{spec} must define run(env, prompt)")
    return cls


def agent_kind(name: str) -> str:
    return "builtin" if name in BUILTIN else "plugin"


def make_agent(name: str, **kwargs):
    if name in BASELINES:
        return BASELINES[name]()
    if name == "claude":
        from .claude import ClaudeAgent
        return ClaudeAgent(**kwargs)
    if name.startswith("cmd:"):
        from ..mcp_bridge import CommandAgent
        return CommandAgent(name[4:], **kwargs)
    if name == "serve":
        from ..mcp_bridge import ServeAgent
        return ServeAgent(**kwargs)
    return load_agent_class(name)(**kwargs)
