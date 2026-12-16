# Workflows and persistence

## Decide where to put dependencies

Use steps within one Harness when one worker can own the task. Use a Job
for each independently checked objective when workers, workspaces or budgets
differ. Pass artifacts through explicit files. Declaring a dependency orders
jobs and blocks failed descendants. It does not copy files between directories.

```python
from tempfile import TemporaryDirectory
from rangers import Agent, Budget, Goal, Harness, Job, ScriptedBackend, Workflow

with TemporaryDirectory() as root:
    worker = Agent("fixture", cwd=root, backend=ScriptedBackend([]))
    checks = Harness(budget=Budget(max_attempts=0))
    graph = Workflow(
        Job("build", worker, checks, Goal("Build", ["test -s artifact"])),
        Job("package", worker, checks, Goal("Package", ["test -s archive"]),
            depends_on=["build"]),
    )
    report = graph.run()
    assert not report.achieved
    assert report.blocked["package"] == ["build"]
```

## Inspect execution

- Give jobs distinct names and pass `depends_on` as a sequence. Missing
  dependencies and cycles fail during construction.
- Review `graph.preflight()` before live use. Jobs execute sequentially.
  Independent branches can continue after a failed result. A backend
  exception propagates.
- Inspect `report.runs` for dispatched jobs, `report.blocked` for skipped
  descendants and `report.checks` for final verification. A later edit can
  invalidate a passing job. Check `report.achieved` before using artifacts.
- `graph.run(log_path="runs.jsonl")` appends metrics per dispatched job.
  Final verification has a separate timeout and no worker attempts.

## Reopen work in another session

Save an `AgentBundle(Agent(model, system=...), skills={"Currency": text})`
with a named backend and no working directory. Load it with
`AgentBundle.load(path)` and call `.bind(cwd=project, model=worker_id)`.
Skills are inline text. Keep credentials outside the bundle.

Use `goal.save(path)` and `Goal.load(path)` for the acceptance contract.
Both save methods require new files. Review the stored commands before
running them. Keep these records outside worker write access. Reuse the
workspace to recheck existing artifacts. Each run starts with fresh limits
and no restored chat or in-flight actions. Sum spending across runs if
there is a campaign-wide cap.

Run `python -m rangers.recipes.workflow` to see the second session skip
both worker calls after the existing artifacts pass.

## Supervise work in progress

Run `python -m rangers.recipes.supervised --output plain` offline first.
Use `Runtime.start(agent, goal)` inside an event loop, retain the session,
and inspect `await session.result()` for verified success and cost.
Register async checkers with `@runtime.watch(every=2)`. Use fixed host
checks via `await ctx.gate(command)`, then `await ctx.tell(observation)`.
CLI feedback waits for a future call. Use `transport="codex-app-server"`
for live steering and typed `@runtime.tool` functions. These run with host
privileges. Keep the final gate independent of the worker and checker.

With the MCP extra installed, configure the parent to launch
`rangers mcp rangers.recipes.supervised:pipelines`. Start the registered
invoice pipeline, save its run ID, page through events by cursor and poll
the result. Stop cancels the run. See the [integration guide](https://github.com/AlexKay28/rangers/blob/main/docs/PROGRAMMABLE.md#supervise-a-running-agent).
