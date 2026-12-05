"""The full repair tier: diagnose → fix → transform → commit, rail-gated.

    python ship_fix.py /path/to/project "python -m pytest -q -k tokens"

Shows the shipped primitives composing: `fix()` with a mechanical gate,
`transform()` batch edits rail-checked per file, and `commit()` staging
only the allowed paths. Requires an authenticated harness CLI.
"""

import sys
from pathlib import Path

import ranger

# the demo's knobs: one railed run, sized so the batch stays reviewable
EXPECTED_ARGC = 3        # program + project + failing test command
RUN_TIMEOUT_S = 600      # per agent run
FIX_MAX_ITER = 2         # bounded repair rounds
TRANSFORM_BATCH = 20     # files per transform() batch
DIAG_TAIL_CHARS = 400    # how much of a diagnosis the failure story keeps
ERROR_SNIPPET = 80       # per-file error excerpt on stdout
MSG_SNIPPET = 60         # commit message prefix taken from the command


def main() -> None:
    if len(sys.argv) < EXPECTED_ARGC:
        raise SystemExit(
            "usage: ship_fix.py /path/to/project 'failing test command'")
    target = Path(sys.argv[1]).resolve()
    command = sys.argv[2]

    agent = ranger.Ranger(
        cwd=target, timeout=RUN_TIMEOUT_S,
        allow=["src/**", "tests/**"],           # only these may change
        deny=["**/.env", "**/secrets*"],        # never these; deny wins
        snapshots=True,                         # recoverable rounds
    )

    agent.costs_reset()
    result = agent.fix(f"this command fails: {command}",
                       gate_cmd=command, max_iter=FIX_MAX_ITER)
    print("fix:", result["status"], "·", result["iterations"], "round(s)")
    if result["status"] != "FIXED":
        print("diagnosis tail:", result["diagnosis"][-DIAG_TAIL_CHARS:])
        return

    # batch touch-up with per-file honesty: an error entry never stops
    # the batch, and rails refuse anything outside allow/deny first
    for row in agent.transform("src/**/*.py", "add a one-line module docstring "
                                "if missing", max_files=TRANSFORM_BATCH):
        if "error" in row:
            print("skip:", row["file"], "->", row["error"][:ERROR_SNIPPET])
        else:
            print("done:", row["file"])

    # stage + commit only the allowed paths; never a push anywhere
    print("commit:", agent.commit(
        "fix: " + command[:MSG_SNIPPET],
        allow=["src/**", "tests/**"]))
    print("this run cost:", agent.costs)


if __name__ == "__main__":
    main()
