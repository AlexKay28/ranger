"""Compare a one-shot invoice workflow with verification and repair, offline."""

import json

from rangers import Ranger, ScriptedBackend, evaluate

from examples.verified_invoice import LINES, TASK, verify


def invoice_task(lines):
    expected = sum(row["qty"] * row["cents"] for row in lines)
    fixture = json.dumps(lines)

    def setup(cwd):
        (cwd / "lines.json").write_text(fixture, encoding="utf-8")

    def accept(cwd):
        return verify(cwd / "summary.json", expected) == ""

    return {"instruction": TASK, "setup": setup, "verify": accept}


def invoice_responses(cwd):
    def summarize(use_quantities):
        rows = json.loads((cwd / "lines.json").read_text(encoding="utf-8"))
        total = sum(row["cents"] * (row["qty"] if use_quantities else 1) for row in rows)
        (cwd / "summary.json").write_text(json.dumps({"total_cents": total}), encoding="utf-8")
        return "Wrote summary.json."

    return [lambda prompt: summarize(False), lambda prompt: summarize(True)]


def invoice_workflow(repair):
    def run(task):
        backend = ScriptedBackend(invoice_responses(task.cwd))
        agent = Ranger(backend=backend, cwd=task.cwd, pretty=False)
        agent.goal(task.instruction)
        first_pass = task.check()
        if repair and not first_pass:
            agent.goal(task.instruction + " The total failed verification. Recheck quantities.")
        return {"goal_calls": len(backend.prompts), "model_calls": 0}

    return run


def main():
    tasks = {
        "single-unit lines": invoice_task([{"qty": 1, "cents": 350}, {"qty": 1, "cents": 125}]),
        "multi-unit lines": invoice_task(LINES),
    }
    workflows = {"one shot": invoice_workflow(False), "verify and repair": invoice_workflow(True)}
    print(json.dumps(evaluate(workflows, tasks, repetitions=2), indent=2))


if __name__ == "__main__":
    main()
