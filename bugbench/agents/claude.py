"""Claude as the agent under test: a Messages API tool-use loop over the env's tools.

A manual loop (rather than the SDK tool runner) is used on purpose: the
benchmark has to meter every step, enforce the step/time budget, and record
the exact trajectory.

No refusal fallback is configured: a benchmark run must be served by the model
being measured, so a refusal ends the episode and is reported as such.
"""
import anthropic

from ..env import SYSTEM_PROMPT, TOOLS


class ClaudeAgent:
    def __init__(self, model: str = "claude-opus-5-5", effort: str = "high", max_tokens: int = 16000,
                 client=None):
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.name = f"claude:{model}:{effort}"
        # `client` lets the dry-run plug in a scripted stand-in with the same interface.
        self.client = client if client is not None else anthropic.Anthropic()

    def run(self, env, prompt: str) -> dict:
        messages = [{"role": "user", "content": prompt}]
        usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                 "cache_creation_input_tokens": 0, "api_calls": 0}
        stop = "budget"
        while not env.done:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort},
                cache_control={"type": "ephemeral"},
            )
            usage["api_calls"] += 1
            for key in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                        "cache_creation_input_tokens"):
                usage[key] += getattr(response.usage, key, 0) or 0

            if response.stop_reason == "refusal":
                stop = "refusal"
                break
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "pause_turn":
                continue

            tool_uses = [b for b in response.content if b.type == "tool_use"]
            if not tool_uses:
                # The model ended its turn without calling submit: nudge once, then stop.
                if stop == "nudged":
                    stop = "ended_without_submit"
                    break
                stop = "nudged"
                messages.append({"role": "user", "content":
                                 "Continue working on the issue. When the fix is verified, call submit."})
                continue

            results = []
            for block in tool_uses:
                if env.done:
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": "Episode is over.", "is_error": True})
                    continue
                r = env.step(block.name, block.input)
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": r.observation or "(no output)", "is_error": r.is_error})
            messages.append({"role": "user", "content": results})
            if env.submitted:
                stop = "submitted"

        return {"stop": stop, "usage": usage}
