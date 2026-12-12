"""Run a real verification loop locally with a scripted worker and no model."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Harness, Ranger, Step


class ScriptedWorker(Ranger):
    """Simulate a misleading report followed by a real repair."""

    def goal(self, instruction, **options):
        target = Path(self.cwd) / "answer.txt"
        if not target.exists():
            target.write_text("41\n", encoding="utf-8")
            return "Done! Everything passes."
        target.write_text("42\n", encoding="utf-8")
        return "Corrected the answer."


def make_harness(budget):
    return Harness(
        Step("answer", "Write 42 to answer.txt", "grep -qx 42 answer.txt", budget),
        Step("accept", "Verify a single line", 'test "$(wc -l < answer.txt)" -eq 1', 0),
    )


def main():
    for budget in (1, 2):
        harness = make_harness(budget)
        print(json.dumps(harness.plan()))
        with TemporaryDirectory() as workdir:
            result = harness.run(ScriptedWorker(cwd=workdir))
            # For live inference, use Ranger(cwd=workdir) instead.
        print(f"{budget=}, achieved={result.achieved}, attempts={result.iterations}")

        # The workspace is gone. Check the decision logic against saved evidence.
        events = json.loads(json.dumps(result.events))
        assert harness.replay(events) == result
        assert result.achieved == (budget == 2)


if __name__ == "__main__":
    main()
