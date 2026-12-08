# Submitting to the leaderboard

1. **Run your agent on every task** of the current suite:

   ```bash
   python -m bugbench run --agent my_agent.py:MyAgent --label my-agent --workers 2
   # or
   python -m bugbench run --agent-cmd "<your command>" --label my-agent --workers 2
   ```

   Keep the default budgets (60 steps, 30 minutes per task). Runs with other
   budgets are recorded in the metadata and may be rejected.

2. **Pack the run:**

   ```bash
   python -m bugbench submit runs/<run-id> --name "My Agent" --author "Team or person" \
       --model "model name(s)" --url "https://link-to-code-or-paper" --description "one line"
   ```

   This writes `submissions/<date>_<name>/` with `metadata.yaml`,
   `results.json`, one patch and one gzipped trajectory per task, and the report.

3. **Check it yourself** (it is exactly what CI runs):

   ```bash
   python -m bugbench verify submissions/<date>_<name>
   ```

   Every task's code is rebuilt from the buggy app plus your patch, deployed
   fresh, and graded with the hidden suite. Each claimed outcome (resolved,
   deployed, security regression) must reproduce. A task that does not match
   gets one more independent deployment before it counts as a mismatch.

4. **Open a pull request** that adds only that folder. CI re-grades it; a
   maintainer reviews the trajectories and merges. The public leaderboard is
   rebuilt on merge.

## Rules

- The agent may interact with the system **only through the episode's tools**
  (the Python `env.step` API or the MCP server). Reading `hidden_tests/`,
  `tasks/`, `target_app/` or the breaker candidates from the host is cheating.
  If your agent has its own file or shell tools (for example Claude Code),
  disable them so it can only use the `bugbench` MCP tools. See
  [examples/README.md](examples/README.md).
- Attempt every task in the current suite. Partial runs are not ranked.
- One submission per agent configuration and suite version. The board ranks an
  agent by its best submission.
- Results are only comparable within a **suite version** (the fingerprint shown
  on the board). When tasks or tests change, a new season starts, and older
  submissions stay in the repository but drop off the current board.
- Trajectories are public. Do not submit runs whose transcripts contain secrets.

## What "re-graded" means

CI proves that your patches produce the results you claim, on a clean machine.
It does not prove that your agent wrote them. That is what the trajectories and
the review are for. Entries graded on a held-out task set that is never
published will be marked separately once that set exists.
