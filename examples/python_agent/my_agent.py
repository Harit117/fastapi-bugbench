"""Template for a Python agent. Copy this file, put your model in the loop.

    python -m bugbench run --agent examples/python_agent/my_agent.py:MyAgent \
        --label my-agent --agent-arg max_turns=40 --tasks pagination-offset

The harness calls run(env, prompt) once per task on a freshly deployed system.
Everything the agent does goes through env.step(tool, args). See
bugbench/agent_api.py for the full interface, and bugbench/agents/claude.py for
a complete model-driven agent (Claude Messages API with tool use).
"""


class MyAgent:
    def __init__(self, max_turns: int = 40, **config):
        self.max_turns = max_turns
        self.config = config

    def decide(self, history: list[dict]) -> tuple[str, dict]:
        """Replace this with a model call that picks the next tool.

        env.system_prompt + prompt are the instructions, env.tools are the tool
        schemas (bugbench.agent_api.to_openai_tools converts them), and history
        holds every (tool, args, observation) so far.
        """
        script = [
            ("bash", {"command": "curl -s \"$API_URL/health/ready\"; echo; ls app app/routers"}),
            ("service_logs", {"service": "api", "tail": 20}),
            ("submit", {"summary": "template agent: investigated only, no fix"}),
        ]
        return script[min(len(history), len(script) - 1)]

    def run(self, env, prompt: str) -> dict:
        history = []
        for _ in range(self.max_turns):
            tool, args = self.decide(history)
            result = env.step(tool, args)
            history.append({"tool": tool, "args": args, "observation": result.observation,
                            "is_error": result.is_error})
            if result.done:
                break
        # Anything returned here is saved in result.json as agent_info.
        # Report model usage under "usage" to have tokens shown in the report.
        return {"turns": len(history), "usage": {"input_tokens": 0, "output_tokens": 0}}
