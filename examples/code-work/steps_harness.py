"""Issue-#92 recipe: bounded verification steps over a harness — offline.

    python steps_harness.py

THE PATTERN. `ranger.Step(name, instruction, gate, max_iter)` names one
goal, the MECHANICAL check that decides it and a hard budget of goal
calls; `ranger.Harness(*steps)` is the ordered, validated definition.
One contract, demonstrated end to end below:

  - the plan is JSON (`harness.plan()` — ordered steps plus the
    maximum total goal calls), priced BEFORE any run decides to pay;
  - every gate runs FIRST: a step that is already green passes at
    ZERO agent calls;
  - a red gate spends AT MOST its budget of memory-free, retry-free
    goal calls (`memory=False, session=None, retries=0`), each
    followed by a gate re-check, and the gate's own exit code + output
    ride the goal prompt as UNTRUSTED evidence;
  - the first exhausted step stops the harness and every downstream
    step is reported `skipped` — nothing runs past an unmet bar.

Runnable OFFLINE: no harness CLI, no API key. The "agent" is the
scripted `OfflineRanger` below — same `do(prompt, **ov)` shape as the
real one — and the gates are plain shell checks over a throwaway
tempdir project. To run it against a REAL agent, substitute the one
marked line:

    agent = ranger.Ranger(backend="opencode", cwd=project)

…keep everything else unchanged: the steps, the plan and the harness
API are identical over any Ranger.
"""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import ranger

#: how many scripted fixes the offline agent knows (enough to flip the
#: "changelog" step green; the "coverage" step gets none and so stays
#: red for every attempt — the budget-exhaustion demo)
SCRIPTED_FIXES = 2


class OfflineRanger:
    """A scripted stand-in for `ranger.Ranger` — the offline twin.

    Implements the ONE method the harness calls — `do(prompt, **ov)`,
    counting every call so the demo can prove the passing step cost
    zero. Over a real backend the same goal call is one headless CLI
    run per attempt.
    """

    def __init__(self, project: Path):
        self.project = project
        self.calls = 0

    def do(self, prompt: str, **ov) -> str:
        self.calls += 1
        if "CHANGELOG" in prompt:
            (self.project / "CHANGELOG.md").write_text("# changelog\n")
            return "wrote CHANGELOG.md"
        return "no fix available for this goal"


def shell_gate(project: Path, command: str):
    """One mechanical gate: (rc, output) — the evidence-carrying shape.

    Plain subprocess: files and exit codes decide, no model opinion
    involved. Over a real agent you can equally use the boolean
    convention — `lambda: agent.gate(command)` — the harness accepts
    both (see `gate_evidence` in `ranger/_steps.py`).
    """
    done = subprocess.run(command, shell=True, cwd=project,
                          capture_output=True, text=True)
    return done.returncode, (done.stdout + done.stderr).strip()


def main() -> None:
    with TemporaryDirectory(prefix="ranger-steps-") as directory:
        project = Path(directory)
        agent = OfflineRanger(project)

        harness = ranger.Harness(
            ranger.Step(
                "changelog green", "create the file CHANGELOG.md",
                lambda: shell_gate(project, "test -f CHANGELOG.md"),
                max_iter=SCRIPTED_FIXES),
            ranger.Step(
                "config green", "keep the config check green",
                lambda: shell_gate(project, "test -f pyproject.toml"),
                max_iter=1),
            ranger.Step(
                "coverage", "raise test coverage to 100%",
                lambda: shell_gate(project,
                                   "test -f coverage-report"),
                max_iter=1),
            ranger.Step(
                "ship", "tag the release only when everything is green",
                lambda: shell_gate(project, "test -f RELEASE"),
                max_iter=1),
        )

        # the plan is plain JSON — logs and supervisors can read it
        (project / "pyproject.toml").write_text("[project]\n")
        print("[plan]", json.dumps(harness.plan()))
        result = harness.run(agent)

        for row in result["steps"]:
            print(f"[{row['status']:>9}] {row['name']}: "
                  f"{row['attempts']} goal call(s), gate rc={row['rc']}")
        print("[completed]", result["completed"], "· failed step:",
              result["failed_step"])
        print(f"[cost] {agent.calls} of at most "
              f"{harness.plan()['max_goal_calls']} goal calls spent")


if __name__ == "__main__":
    main()
