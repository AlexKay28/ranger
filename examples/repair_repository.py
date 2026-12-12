"""Repair a temporary Python project and run targeted and full regression gates."""

import shlex
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Harness, Ranger, ScriptedBackend, Step


BROKEN = """\
def read_counts(text):
    return [int(line) for line in text.splitlines()]
"""
CHECKS = """\
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from counts import read_counts


class CountsTests(unittest.TestCase):
    def test_blank_lines(self):
        self.assertEqual(read_counts("2\\n\\n3\\n"), [2, 3])

    def test_existing_inputs(self):
        self.assertEqual(read_counts(" 2\\n-3\\n"), [2, -3])


if __name__ == "__main__":
    unittest.main()
"""


def repair_project(worktree, checks):
    source = worktree / "counts.py"
    source.write_text(BROKEN, encoding="utf-8")

    def patch(condition):
        updated = BROKEN.replace("text.splitlines()]", f"text.splitlines() if {condition}]")
        source.write_text(updated, encoding="utf-8")
        return "Updated counts.py."

    command = f"{shlex.quote(sys.executable)} -B {shlex.quote(str(checks))} -q"
    pipeline = Harness(
        Step("blank lines", "Ignore blank lines in counts.py.",
             f"{command} CountsTests.test_blank_lines", max_iter=1),
        Step("regressions", "Fix regressions in counts.py and keep ignoring blank lines.",
             command, max_iter=1),
        Step("final verification", "Check the final source.", command, max_iter=0),
    )
    # The first edit handles empty lines but drops signed and padded numbers.
    backend = ScriptedBackend([lambda prompt: patch("line.isdigit()"),
                               lambda prompt: patch("line.strip()")])
    result = pipeline.run(Ranger(backend=backend, cwd=worktree, timeout=10, pretty=False))
    for event in result.events:
        if event["kind"] == "gate":
            status = "passed" if event["code"] == 0 else "failed"
            print(f"{event['step']} (attempt {event['attempt']}): {status}")
    print(f"Verified={result.achieved}, goal calls={result.iterations}")
    if not result.achieved:
        raise SystemExit(result.events[-1]["output"])


def main():
    with TemporaryDirectory() as workdir:
        root = Path(workdir)
        worktree = root / "project"
        worktree.mkdir()
        checks = root / "check_counts.py"
        checks.write_text(CHECKS, encoding="utf-8")
        repair_project(worktree, checks)


if __name__ == "__main__":
    main()
