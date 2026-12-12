---
name: rangers
description: Build and test Python workflows using the programmable rangers package. Use for Decider, Agent, AgentBundle, Goal, Harness, Step, Workflow, Job, verification gates, replay, cost telemetry, evaluate, or optimize. Existing singular ranger workflows use a separate API.
---

# Program a verified agent workflow

Check the project's imports first. The distribution `rangers` ships two
distinct APIs. Use `from rangers import ...` for the workflow below.
Keep existing `from ranger import ...` code on the singular API unless
migration is requested. Its steps take callables and its gate returns a bool.

## Get a working starting point

Use the project's Python interpreter. From this checkout or a wheel that
includes the CLI, run these offline commands.

- `python -m rangers demo` runs a scripted repair with real shell checks in a temporary directory.
- `python -m rangers demo --source` prints the runnable Python to adapt.
- `python -m rangers api Harness.run` shows the installed signature and docstring.
- `python -m rangers api --json` lists public entry points and signatures.

Use `python -m rangers init DIR` to create a new project with passing and
failing fixtures. Run `python -m unittest -v` there. For model transfer,
read `python -m rangers examples harness_transfer`. Use `doctor --backend codex`
or `doctor --backend opencode` to check executable availability before live use.
Inspect a saved trace or metrics log with `python -m rangers explain FILE --json`.

On 0.13.0, use `python -c "import inspect, rangers as r; print(r.__version__, inspect.signature(r.Harness.run))"` instead.

## Choose a workflow

- For model routing, use `Decider.decide(question, options, evidence=...)` and branch on `.choice`. Keep gates independent and count decision costs separately. See `python -m rangers examples decider`.
- For one local command, use `Ranger().gate(command)`. Inspect `.ok`, `.code` and `.output`. A timeout has `code=None`. A model's `check()` is a judgment.
- For one repair, use `Ranger(cwd=project).loop(instruction, gate=command, max_iter=2)`.
- For a reusable method, separate worker configuration, goal and budget as below. For ordered subtasks use `Harness(Step(name, instruction, command, max_iter=2), ..., final_checks=[...])`.
- For comparisons use `evaluate(harnesses, tasks, agents=agents)`. Each task needs an instruction, checks and an independent `verify(path) -> bool`. Give each scripted run a fresh backend via an agent factory. Keep holdout cases out of `optimize` proposals.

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

## Reuse a worker across tasks

- Read `python -m rangers examples workflow` for a complete two-worker example.
- Use `AgentBundle` for a portable agent and Markdown skills. Bind local
  paths and fixtures with `.bind()`. Use `discover_backends()` to inspect PATH.
- Use `Goal.save()` and `Goal.load()` for trusted objectives. Review shell
  checks before running. Every invocation gets a fresh budget.
- Use `Workflow(Job(...), ...)` for dependencies. Inspect `.blocked` and
  `.checks` as well as `.runs`. A later edit may invalidate an earlier job.

## Verify and report

Before switching workers, compare `plan.preflight(worker, goal)` for each Agent.
Check `plan_hash`, `first_call_blocked_by`, `cost_priority` and `warnings`.
Use `python -m rangers examples preflight` for runnable source.

1. Choose a trusted, repeatable command that fails on a known bad result and passes on a good one. Gates run on the host. Never construct commands from unchecked model output.
2. Start offline. `ScriptedBackend` replaces inference only. Live calls require a configured backend CLI, can edit files and may cost money. A system prompt cannot enforce filesystem restrictions.
3. Inspect `run.achieved`, `run.failed_step`, `run.get("stop_reason")` and `run.events[-1]`. A green initial gate needs zero goals. Propagate a failed result to the caller. Handle `RangerError` separately.
4. Report `run.attempts`, `run.duration`, `run.cost_usd` and `run.metrics.cost_source`. Unknown cost is not zero. A USD cap needs both `Budget(max_cost=..., max_call_cost=...)` values. It controls dispatch, not provider billing.
5. Save `run.metrics` for analysis. Treat `run.trace` as private. Replay checks recorded decisions. Re-run the gates to verify current files.
