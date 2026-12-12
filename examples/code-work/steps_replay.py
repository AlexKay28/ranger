"""Issue-#93 recipe: record a harness run, replay it offline — and
watch tampering refuse.

    python steps_replay.py

THE PATTERN. `harness.run(agent, trace=events)` records the run's
DECISIONS as ONE ordered JSON-safe stream — the whole definition in
a plan header, every gate evaluation (step, attempt, gate identity,
observed rc/output), every rendered goal prompt, and the final
result; `harness.replay(events)` walks the SAME control flow with NO
shell and NO model, binding each event to the definition and
refusing the FIRST divergence with a ValueError that names its
index. A replay proves the definition still matches the trace — it
is NOT a fresh verification of the live world (files change; only a
fresh `run()` checks current state).

Runnable OFFLINE: no harness CLI, no API key, real shell gates over
a throwaway tempdir project, and a scripted agent (same
`do(prompt, **ov)` shape as the real Ranger — to record a REAL run,
substitute the one marked line).
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import ranger


class OfflineRanger:
    """A scripted stand-in for `ranger.Ranger` — the offline twin."""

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
    """One mechanical gate: (rc, output) — the evidence-carrying shape."""
    import subprocess
    done = subprocess.run(command, shell=True, cwd=project,
                          capture_output=True, text=True)
    return done.returncode, (done.stdout + done.stderr).strip()


def build_harness(project: Path) -> "ranger.Harness":
    """The SAME definition builder for record and replay — replay binds
    the trace to whatever this returns."""
    return ranger.Harness(
        ranger.Step(
            "changelog", "create the file CHANGELOG.md",
            lambda: shell_gate(project, "test -f CHANGELOG.md"),
            max_iter=1),
        ranger.Step(
            "config", "keep the config check green",
            lambda: shell_gate(project, "test -f pyproject.toml"),
            max_iter=1),
    )


def main() -> None:
    with TemporaryDirectory(prefix="ranger-replay-") as directory:
        project = Path(directory)
        path = project / "trace.json"
        (project / "pyproject.toml").write_text("[project]\n")
        agent = OfflineRanger(project)    # the one line to swap for a
        # real agent: agent = ranger.Ranger(backend="opencode", cwd=project)

        trace = []
        result = build_harness(project).run(agent, trace=trace)
        path.write_text(json.dumps(trace))          # a REAL JSON file
        print("[recorded]", len(trace), "events ->", path.name)
        for row in result["steps"]:
            print(f"  [{row['status']:>8}] {row['name']}")

        from_disk = json.loads(path.read_text())
        replayed = build_harness(project).replay(from_disk)
        print("[replayed]", "outcome reproduced:",
              replayed == result, "- no gate ran, no model called")

        tampered = json.loads(path.read_text())
        tampered[2]["prompt"] += " (tampered)"      # edit the instruction
        path.write_text(json.dumps(tampered))
        try:
            build_harness(project).replay(json.loads(path.read_text()))
        except ValueError as refusal:
            print("[refused ]", refusal)


if __name__ == "__main__":
    main()
