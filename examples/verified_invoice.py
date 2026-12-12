"""Generate an invoice summary with a Python acceptance check. Offline by default."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from rangers import Harness, Ranger, Step


LINES = [{"qty": 2, "cents": 350}, {"qty": 1, "cents": 125}]
TASK = (
    "Read lines.json. Write summary.json with exactly one integer field, "
    "total_cents, equal to the sum of qty times cents. Only edit summary.json."
)
PIPELINE = Harness(Step("invoice", TASK, "verify-total", max_iter=2))


def verify(path, expected):
    """Return a short diagnostic, or an empty string on success."""
    if not path.is_file():
        return "summary.json is missing"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return "summary.json must be valid UTF-8 JSON"
    if not isinstance(data, dict) or set(data) != {"total_cents"}:
        return "Expected an object with only total_cents"
    value = data["total_cents"]
    if type(value) is not int:
        return "total_cents must be an integer"
    if value != expected:
        return f"Got {value} cents. Check quantities and use integer cents."
    return ""


class InvoiceWorker:
    """Keep the original input and the acceptance rule in the host process."""

    def __init__(self, directory, lines, goal):
        self.path = directory / "summary.json"
        self.expected = sum(row["qty"] * row["cents"] for row in lines)
        self.goal = goal

    def gate(self, command):
        if command != "verify-total":
            raise ValueError("Unknown invoice check")
        error = verify(self.path, self.expected)
        return SimpleNamespace(code=1 if error else 0, output=error)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["opencode", "codex"],
                        help="Opt into a real agent run with the selected CLI")
    args = parser.parse_args()
    with TemporaryDirectory() as workdir:
        root = Path(workdir)
        (root / "lines.json").write_text(json.dumps(LINES), encoding="utf-8")

        # First try ignores quantity. The second fixes it after gate feedback.
        answers = iter([475, 825])

        def scripted_goal(instruction, **options):
            total = next(answers)
            (root / "summary.json").write_text(
                json.dumps({"total_cents": total}), encoding="utf-8"
            )
            return f"Wrote {total} cents"

        goal = scripted_goal
        if args.backend:
            goal = Ranger(cwd=root, backend=args.backend, timeout=90).goal
        result = PIPELINE.run(InvoiceWorker(root, LINES, goal))
        for event in result.events:
            if event["kind"] == "gate":
                print(event["output"] or "Invoice verified")
            else:
                print(event["report"])
        if not result.achieved:
            raise SystemExit("Invoice failed verification")
        print((root / "summary.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    main()
