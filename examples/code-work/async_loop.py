"""Bounded async repair loop — the `until` twin next to other awaited work.

    python async_loop.py /path/to/project "python -m pytest -q"

The honesty contract is the sync loop's, unchanged: the shell command is
the source of truth (never the agent's report), the pre-check refuses
vacuous greens, `max_iter` never buys a sympathy iteration, and
`token_budget` bounds spend as well as rounds (a budget stop carries
`budget_exhausted: True`, never success). Cancelling the awaitable kills
the CLI subprocess and raises KeyboardInterrupt with the partial-state
note — the documented CancelledError mapping of the loop twins.

Useful when the loop must compose with other awaited calls (a UI, an
async runner, sibling twins) — that is all "async" means here: the await
points move, the contract does not (law 6: no runtime, plain awaitables).
"""

import asyncio
import sys
from pathlib import Path

import ranger

# the loop's declared bounds — the honesty contract the twins share
EXPECTED_ARGC = 3       # program + project + test command
RUN_TIMEOUT_S = 180      # per agent run
LOOP_MAX_ITER = 2        # bounded rounds, never a sympathy iteration
TOKEN_BUDGET = 30_000    # spend bound alongside the round bound


async def main() -> None:
    if len(sys.argv) < EXPECTED_ARGC:
        raise SystemExit("usage: async_loop.py /path/to/project 'test command'")
    target = Path(sys.argv[1]).resolve()
    command = sys.argv[2]
    agent = ranger.Ranger(cwd=target, timeout=RUN_TIMEOUT_S)

    # compose freely: this gate can run alongside any other awaited work
    if agent.gate(command):
        print("already green; no agent run needed")
        return

    agent.costs_reset()  # bounded accounting: report what THIS loop cost
    result = await agent.until_async(
        "Make this test command pass. First reproduce its failure, make "
        "the smallest correct fix, and rerun only relevant tests before "
        "reporting: " + command,
        gate_cmd=command,          # blocking subprocess seam, same as until()
        max_iter=LOOP_MAX_ITER,
        token_budget=TOKEN_BUDGET,
        rollback_on_fail=True,     # a red budget restores the tree
    )
    print("passed:", result["achieved"], "attempts:", result["iterations"])
    if result.get("budget_exhausted"):
        print("stopped by token_budget, not by max_iter")
    if result.get("rolled_back"):
        print("rolled back to", result["rollback"]["tag"],
              "— restored", len(result["rollback"]["restored"]), "path(s)")
    print("cost this loop:", agent.costs)
    print("last report:\n", result["report"])
    if not result["achieved"]:
        raise SystemExit("test command is still red; inspect last_gate first: "
                         + result["last_gate"]["output"])


if __name__ == "__main__":
    asyncio.run(main())
