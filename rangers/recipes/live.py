"""Watch a two-worker invoice repair. Scripted models and prices, real shell gates."""

import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Agent, Budget, Goal, Harness, Job, ScriptedBackend, Step, Workflow, progress


def main():
    with TemporaryDirectory() as root:
        total = Path(root) / "total"
        receipt = Path(root) / "receipt"

        def edit(path, text, message):
            def respond(prompt):
                progress(message)
                if sys.stderr.isatty():
                    time.sleep(1.4)
                path.write_text(text)
                return "Saved"
            return respond

        calculate = Agent("TERRA", cwd=root, estimated_call_usd=0.02, backend=ScriptedBackend([
            edit(total, "125", "Drafting an invoice from the unit price"),
            edit(total, "375", "First check failed. Multiplying 3 units by 125 cents"),
        ]))
        publish = Agent("Publisher", cwd=root, estimated_call_usd=0.01,
                        backend=ScriptedBackend([edit(receipt, "Total 375 cents",
                                                      "Formatting the verified total as a receipt")]))
        method = Harness(Step("Compute total", "Write total", "grep -qx 375 total", 2),
                         budget=Budget(max_attempts=2, max_seconds=15))
        verify = Harness(Step("Write receipt", "Format receipt", "test -s receipt", 1))
        graph = Workflow(
            Job("Invoice", calculate, method, Goal("Price three items", ["grep -qx 375 total"])),
            Job("Receipt", publish, verify, Goal("Print receipt", ["grep -qx 'Total 375 cents' receipt"]),
                depends_on=["Invoice"]),
        )
        result = graph.run()
        print(f"Scripted demo · achieved={result.achieved} · attempts={result.attempts}")
        if not result.achieved:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
