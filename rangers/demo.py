"""One failed repair, one successful repair, and a final independent check."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Agent, Budget, Goal, Harness, ScriptedBackend


def run_repair(max_attempts=2):
    with TemporaryDirectory() as project:
        target = Path(project) / "answer.txt"

        def draft(prompt):
            target.write_text("41\n", encoding="utf-8")
            return "Done"

        def repair(prompt):
            target.write_text("42\n", encoding="utf-8")
            return "Corrected the answer"

        worker = Agent(model="fixture", cwd=project, backend=ScriptedBackend([draft, repair]))
        goal = Goal("Write the result of 6 times 7 to answer.txt", checks=["grep -qx 42 answer.txt"])
        harness = Harness(budget=Budget(max_attempts=max_attempts, max_seconds=15), version="demo-v1")
        return harness.run(worker, goal)


def main(trace_path=None):
    run = run_repair()
    if trace_path is not None:
        with trace_path.open("x", encoding="utf-8") as output:
            json.dump(run.trace, output, indent=2)
    for check in run.events:
        if check["kind"] == "gate":
            print(check["step"], "attempt", check["attempt"], "exit", check["code"])
    print(f"achieved={run.achieved} attempts={run.attempts} cost_source={run.metrics.cost_source}")
    if not run.achieved:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
