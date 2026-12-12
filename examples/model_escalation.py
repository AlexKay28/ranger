"""Use a stronger model tier only if a verified low-cost attempt fails, offline."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Harness, Ranger, ScriptedBackend, Step

from examples.compare_harnesses import invoice_responses, invoice_task
from examples.verified_invoice import InvoiceWorker, LINES, TASK


def run_invoice(directory, lines):
    invoice_task(lines)["setup"](directory)
    first_answer, repair_answer = invoice_responses(directory)
    fast_backend = ScriptedBackend([first_answer])
    strong_backend = ScriptedBackend([repair_answer])
    fast = Ranger(model="fast-tier", backend=fast_backend, cwd=directory, pretty=False)
    strong = fast.with_config(model="strong-tier", backend=strong_backend)
    pipeline = Harness(Step("invoice", TASK, "verify-total", max_iter=1))

    result = pipeline.run(InvoiceWorker(directory, lines, fast.goal))
    if not result.achieved:
        print(f"{fast.model} failed verification: {result.events[-1]['output']}")
        result = pipeline.run(InvoiceWorker(directory, lines, strong.goal))

    print(f"Verified={result.achieved}, fast goals={len(fast_backend.prompts)}, "
          f"strong goals={len(strong_backend.prompts)}")
    return result.achieved


def main():
    with TemporaryDirectory() as workdir:
        root = Path(workdir)
        cases = {"single-unit": [dict(row, qty=1) for row in LINES], "multi-unit": LINES}
        for name, lines in cases.items():
            directory = root / name
            directory.mkdir()
            if not run_invoice(directory, lines):
                raise SystemExit(f"Final verification failed for {name} invoice")


if __name__ == "__main__":
    main()
