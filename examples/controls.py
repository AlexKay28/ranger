"""Command & control demo: check, gate, and the settings that steer runs.

Run from this directory against a target project (real agent runs):

    python controls.py /path/to/project

Demonstrates, in order:
  1. gate()      — mechanical results, no model at all
  2. check()     — agent-verified YES/NO verdicts
   3. Python loop — explicit plan -> do -> verify with a mechanical gate
  4. stats=True  — telemetry: agent.last after each command
  5. mode/effort — per-run depth and agent-flavor control
  6. skills      — an operating grant injected into the run
"""

import sys
from pathlib import Path

import rangers

MODEL_ENV_IS_FINE = True  # RANGER_MODEL env or explicit model= both work


def main() -> None:
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    agent = rangers.Ranger(cwd=target, stats=True)

    # 1. gate(): pure subprocess, zero tokens
    readme = agent.gate("test -f README.md")
    print("gate('test -f README.md') ->", readme.ok, readme.code, readme.output)
    print("gate('python --version')   ->", agent.gate("python --version"))

    # 2. check(): the agent verifies for real and must answer YES/NO
    print("check('README mentions the license') ->",
          agent.check("README mentions the license"))
    print("telemetry after check:", agent.last)

    # 3. Python owns the plan -> do -> verify loop.
    for attempt in range(1, 4):
        result = agent.gate("test -f ranger_demo.txt")
        if result:
            print("gate passed in", attempt - 1, "attempt(s)")
            break
        step = agent.ask(
            "Create ranger_demo.txt containing the word done. "
            f"The gate output was:\n{result.output}\n"
            "Name one concrete next step."
        )
        agent.do(step)
    else:
        print("gate still failing after 3 attempts")

    # 4. memory + compact: keep long interactions bounded
    agent.context_compact()
    print("context after compact:", len(agent.context), "message(s)")

    # 5. mode/effort as per-call overrides (mode= picks the opencode agent)
    brief = agent.ask("in one sentence, what is a linter?", effort="low", mode="general")
    print("low-effort answer:", brief)
    print("telemetry:", agent.last)

    # 6. skills: a prose operating grant for a single run
    styled = agent.ask(
        "explain what a diff is",
        skills=["Answer in exactly three bullet points, each under 12 words."],
    )
    print("grant-constrained answer:", styled.splitlines()[:3])


if __name__ == "__main__":
    main()
