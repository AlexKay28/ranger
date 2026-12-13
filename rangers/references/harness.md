# Harnesses and checks

## Pick the smallest control loop

- For one local assertion use `Ranger(cwd=project).gate(command)`. Inspect
  `.ok`, `.code` and `.output`. A timeout has `code=None`. A model's
  `check()` gives a judgment and cannot establish the file state.
- For one repair with feedback use `Ranger(cwd=project).loop(instruction, gate=command, max_iter=2)`.
- For reusable methods keep the strategy and limits in Harness, acceptance
  checks in Goal and model settings in Agent. A step-free Harness needs a Budget.
- For ordered changes use `Harness(Step(name, instruction, command, max_iter=2), ...)`.
  Add `final_checks` for invariants that a later step could invalidate.
  A step with `max_iter=0` checks once without calling a model.

## Test recovery and exhaustion offline

Use a fresh workspace and scripted responses for each trial. A response
string alone cannot change a file. A callback can simulate a worker edit.

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from rangers import Agent, Budget, Goal, Harness, ScriptedBackend

def trial(limit):
    with TemporaryDirectory() as root:
        target = Path(root) / "total"
        target.write_text("0")
        def fix(prompt):
            target.write_text("375")
            return "Updated"
        worker = Agent("fixture", cwd=root, backend=ScriptedBackend(["Done", fix]))
        task = Goal("Write 3 times 125 in total", ["grep -qx 375 total"])
        plan = Harness(budget=Budget(max_attempts=limit, max_seconds=10))
        return plan.run(worker, task)

assert not trial(1).achieved
assert trial(2).achieved
```

## Diagnose a surprising result

1. Check the working directory and run the trusted gate directly. A zero
   exit code before work skips the worker. A stale artifact can hide a bug.
2. Inspect gate events in order. The initial gate has attempt 0. Each worker
   attempt is followed by another check. Gate counts can exceed attempts.
3. If a final check fails, inspect changes made after the last passing gate.
   Run `python -m rangers examples regression_guard` for this pattern.
4. Handle a failed result separately from a raised `RangerError`. Inspect
   `getattr(error, "metrics", None)` for a failed dispatch. Avoid retrying
   side effects until the current state is known.
