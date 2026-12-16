---
name: rangers
description: Build, debug and evaluate Python agent harnesses with Ranger (import rangers). Use when programming Agent and Goal workflows, routing decisions with Decider, checking repairs with shell gates, transferring a strategy between models, or measuring cost per verified success. Use Runtime and Session to supervise async agents, send live checker feedback, register Python tools, stream progress, or connect Codex through App Server and MCP. Also use to distinguish existing import ranger code from the programmable API.
---

# Program a verified Ranger workflow

Read the project's imports and tests before writing code. The PyPI distribution
`rangers` includes two Python APIs. Use `from rangers import ...` for the
examples here. Preserve existing `import ranger` workflows unless migration
is requested. They use callable steps and boolean gates. For that API, see
[the callable reference](https://github.com/AlexKay28/rangers/blob/main/docs/API.md).

## Choose the guide for the task

| Goal | Read | Runnable source |
| --- | --- | --- |
| Build a bounded repair or debug a gate | [Harnesses and checks](references/harness.md) | `python -m rangers demo --source` |
| Select workers or route ambiguous cases | [Decisions and backends](references/decisions.md) | `python -m rangers examples decider` |
| Coordinate jobs and resume from saved files | [Workflows and persistence](references/workflows.md) | `python -m rangers examples workflow` |
| Supervise a running worker or connect Codex | [Live checkers and MCP](references/workflows.md) | `python -m rangers examples supervised` |
| Compare models, analyze failures or reduce cost | [Evaluation and telemetry](references/evaluation.md) | `python -m rangers examples harness_transfer` |

If reading printed instructions without the adjacent files, try
`python -m rangers skill --topic harness` with the guide's filename stem.
Older installations can print example source with the commands above.

## Check the environment

- Use the project's interpreter. Run `python -m rangers api Harness.run` or
  `python -m rangers api --json` to see which signatures are installed.
  The CLI arrived in 0.14.0 and Decider in 0.15.0. On earlier versions use
  `python -c "import inspect, rangers as r; print(r.__version__, inspect.signature(r.Harness.run))"`.
- Run `python -m rangers demo` for an offline repair. For a new project,
  `python -m rangers init DIR` creates an editable example with tests.
  Run `python -m unittest -v` in that directory.
- Before a live run check `python -m rangers doctor --backend codex` or
  `--backend opencode`. This checks executables only. Confirm the model ID,
  workspace, permissions and spending limits separately.

## Start with the acceptance test

Pick a repeatable, host-controlled command. Demonstrate that it rejects a
known bad result and accepts a correct one. Keep checks outside worker write
access when their integrity matters. Gates run on the host even when the
worker is scripted. Never turn untrusted model output into a command.

This function uses live Codex when the initial check fails. For offline
development substitute a fresh ScriptedBackend as shown in the harness guide.

```python
from rangers import Agent, Budget, Goal, Harness

def repair(project, model, command):
    worker = Agent(model=model, backend="codex", cwd=project,
                   system="Preserve the tests. Change only production code.")
    goal = Goal("Fix the failing behavior", checks=[command])
    plan = Harness(strategy="Reproduce first, then make the smallest fix.",
                   version="repair-v1", budget=Budget(max_attempts=2, max_seconds=180))
    return plan.run(worker, goal)
```

## Report what happened

Read `run.achieved` before using the output. Report the failed step and
stop reason when present, worker attempts, duration, cost and cost source.
Distinguish a successful initial check from a successful repair. Keep raw
traces private. A replay describes recorded events. Recheck the current
workspace before claiming it still passes.
