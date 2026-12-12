# How to build a Ranger harness

**Model transfer experiment** — run `python3 -m examples.harness_transfer`
from the checkout. [The example](../rangers/recipes/harness_transfer.py) simulates
a designer improving a worker's method from development failures. A separate
verifier checks the selected worker on unseen input. Prices and responses
are fixtures. See [agent and cost accounting](../docs/PROGRAMMABLE.md#agent-systems-goals-and-telemetry).

Start with a question you can answer without a model. **What observation
would convince you that the work is finished?** Write that check first.
Then give the worker the smallest task that can make it pass.

The examples below use one deliberately small task so you can see exactly
which decisions belong to Python. Run them from the repository root with
Python 3.9 or newer. The default runs use temporary directories, require
no credentials and make no model calls.

## 1. Choose the simplest control flow

| What you need | Start with | What decides success |
|---|---|---|
| A draft, explanation or proposal | `agent.goal(instruction)` | A person or a separate check |
| One observable outcome | `agent.loop(instruction, gate=command, max_iter=2)` | The shell command's exit code |
| Several ordered checks or a custom Python worker | `Harness(*steps).run(worker)` | Each gate in sequence |
| Approval, routing or persistence between calls | `pipeline.next_action(events)` | The host executes each requested action |
| A regression test for recorded decisions | `pipeline.replay(events)` | Consistency of a complete trace |

If a calculation is already deterministic, implement it directly in Python.
Our invoice example uses arithmetic as a stand-in for a real document
extraction task. That makes mistakes easy to diagnose.

## 2. Write the acceptance rule before the prompt

Run [verified_invoice.py](../examples/verified_invoice.py).

```bash
python3 -m examples.verified_invoice
```

The input contains two items at 350 cents and one at 125. A worker that
adds unit prices produces 475. The correct answer is 825. Both answers
can be valid JSON, and both can arrive with a confident report.

The host keeps a copy of the input and calculates the expected total before
the worker starts. It accepts exactly one integer field named `total_cents`
with the correct value. The worker sees a useful diagnostic on failure.

```text
summary.json is missing
Wrote 475 cents
Got 475 cents. Check quantities and use integer cents.
Wrote 825 cents
Invoice verified
{"total_cents": 825}
```

The custom worker maps the fixed name `verify-total` to a Python function.
With an ordinary `Ranger`, the gate string is a local shell command. Keep
commands in trusted code. Never paste model output into a shell command.
A gate that only needs to inspect an artifact should be cheap and safe to
repeat. For high assurance, keep the checker and its inputs outside the
worker's write permissions.

## 3. Budget the repair and protect the final result

In a checkout with parser tests, a useful setup might be

```python
from rangers import Harness, Ranger, Step

pipeline = Harness(
    Step("parser", "Handle blank lines without losing records. Only edit src/.",
         "python -m pytest -q tests/test_parser.py", max_iter=2),
    Step("regression", "Fix regressions while preserving blank-line handling.",
         "python -m pytest -q", max_iter=1),
    Step("accept", "Check the final tree.",
         "python -m pytest -q && git diff --check", max_iter=0),
)
print(pipeline.plan()["max_attempts"])  # 3
```

Choose commands that exist in your project. Run them on a known failure and
a known success first. A missing dependency can consume the whole repair
budget. Diagnose setup errors before sending a worker to edit code.

Once ready, call `result = pipeline.run(Ranger(cwd=".", timeout=120))`.
Read `result.achieved` explicitly. On exhaustion, inspect `result.failed_step`
and `result.events[-1]`. A backend exception needs separate handling.

- Every step checks first. Already passing work costs zero goal calls.
- The budget counts goal calls. Each backend can make several model requests.
  Set `total_timeout` on a Harness for a run deadline and `max_attempts` for
  a shared goal limit. See [budget_controller.py](../examples/budget_controller.py).
- Harness goals run with memory and retries disabled. Put essential constraints
  in each instruction. Files persist across attempts, even on failure.
- Later edits can invalidate an earlier check. Repeat critical checks at the
  end with a zero budget. This final step can reject the tree without editing it.

For a declarative acceptance pass, supply `final_checks=["python -m pytest -q"]`
to `Harness`. [regression_guard.py](../rangers/recipes/regression_guard.py) shows a
later edit undoing a previously passing check.

Try [programmable_harness.py](../examples/programmable_harness.py) to compare
one and two attempts against the same scripted mistake.

## 4. Put approval in Python

```bash
python3 -m examples.approval_queue
```

[approval_queue.py](../examples/approval_queue.py) runs the invoice check,
pauses at a goal, serializes completed events and reconstructs the pending
request. Use `--interactive` for an actual decision. The default simulates approval. One approval allows one goal, even
if the subsequent check fails.

In a service, present the exact request and workspace revision to the approver.
Bind approval to that request, run and revision. Store events in trusted
storage outside the worker's workspace. Coordinate concurrent workers and
handle crashes between a side effect and its recorded completion. Re-reading
a trace alone cannot tell you whether an interrupted action already ran.

Keep traces private. They contain instructions, reports and gate diagnostics.
Replay checks the decisions against recorded evidence. To verify current
files, run the checks again.

## 5. Improve the harness with counterexamples

```bash
python3 -m examples.evaluate_gates
```

[evaluate_gates.py](../examples/evaluate_gates.py) runs two checks against
the same seven labeled artifacts in fresh directories.

| Check | Invalid outputs accepted | Valid outputs rejected |
|---|---:|---:|
| File exists | 4 | 0 |
| Invoice verifier | 0 | 0 |

These numbers measure the checker on these fixtures. To measure worker
quality, run fresh tasks with real workers. Keep input snapshots and budgets
fixed, vary one factor at a time, repeat runs and report first-pass success,
final success, goal calls and elapsed time. Hold back some tasks for a final
comparison. A replay of old reports cannot measure a new prompt or model.

When a run goes wrong, start with the first incorrect decision.

| Symptom | Next experiment |
|---|---|
| Bad output passed | Add the artifact as a negative case and strengthen the gate. |
| Good output failed | Add it as a positive case and remove irrelevant formatting constraints. |
| Same error repeats | Read the exact goal instruction. Make the diagnostic actionable before raising the budget. |
| A later change breaks earlier work | Add a final combined check and reproduce the regression. |
| Checks time out | Run them independently and separate setup problems from task failures. |

For a complete comparison run `python3 -m examples.compare_harnesses`. The
two scripted approaches solve one of two and two of two invoice tasks,
respectively. Both solve one on the first attempt. The improved final
outcome costs an average of 1.5 goals instead of 1. The exercise uses
zero live model calls. Change a rule and rerun before drawing conclusions.

## 6. Switch to a live worker deliberately

After configuring the selected CLI, run **one** of these commands to try a
real model. Calls can cost money and the CLI can modify files. The temporary
directory is cleaned up on exit and provides no security boundary.

```bash
python3 -m examples.verified_invoice --backend codex
python3 -m examples.verified_invoice --backend opencode
```

Only the goal implementation changes. The same host, input, check and
two-attempt budget apply. A live worker might succeed on its first try.

See the [API reference](PROGRAMMABLE.md#programmable-harnesses) for the event fields
and the [design principles](PARADIGM.md) for the reasoning behind the API.
