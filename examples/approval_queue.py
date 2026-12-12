"""Pause before each goal, save progress, and resume with the same workspace."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.verified_invoice import InvoiceWorker, LINES, PIPELINE


def advance(worker, events, *, approve_one=False):
    """Run checks freely. Spend an approval on at most one goal."""
    while (request := PIPELINE.next_action(events)) is not None:
        if request["kind"] == "gate":
            check = worker.gate(request["command"])
            events.append(dict(request, code=check.code, output=check.output))
        else:
            if not approve_one:
                return request
            approve_one = False
            report = worker.goal(request["instruction"], memory=False, retries=0)
            events.append(dict(request, report=report))
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interactive", action="store_true", help="Ask before invoking the scripted worker")
    args = parser.parse_args()
    with TemporaryDirectory() as workdir:
        root = Path(workdir)
        (root / "lines.json").write_text(json.dumps(LINES), encoding="utf-8")
        checkpoint = root / "events.json"

        def scripted_goal(instruction, **options):
            (root / "summary.json").write_text('{"total_cents": 825}', encoding="utf-8")
            return "Prepared the invoice"

        worker = InvoiceWorker(root, LINES, scripted_goal)
        events = []
        pending = advance(worker, events)
        if pending:
            print("Awaiting approval", pending["step"], pending["attempt"])
            print(pending["instruction"])
            checkpoint.write_text(json.dumps(events), encoding="utf-8")

            if args.interactive and input("Approve this one action? [y/N] ").strip().lower() != "y":
                print("Declined. No worker call made.")
                return
            # Offline demonstrations simulate an approval unless --interactive is used.
            restored = json.loads(checkpoint.read_text(encoding="utf-8"))
            if PIPELINE.next_action(restored) != pending:
                raise RuntimeError("The pending action changed")
            events = restored
            if advance(worker, events, approve_one=True):
                raise SystemExit("Another attempt requires a new approval")

        result = PIPELINE.replay(events)
        print(f"Verified={result.achieved}, approved calls={result.iterations}")


if __name__ == "__main__":
    main()
