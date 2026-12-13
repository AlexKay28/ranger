# Evaluation and telemetry

## Transfer a method to a lighter worker

1. Define a representative development set and a separate holdout. Give
   each task an instruction, checks, optional workspace setup and an
   independent `verify(path) -> bool`. A format check may accept a wrong
   invoice total. Verify the arithmetic against the fixture separately.
2. Run `evaluate(harnesses, tasks, agents=agents)` on development tasks.
   Create a fresh scripted backend per run with an agent factory. Keep
   checks, workspace setup and budgets identical across workers.
3. Compare `plan.preflight(worker, goal)["plan_hash"]` to
   `run.metrics.plan_hash`. The hash covers the bound plan. Also record
   the worker configuration and input revision.
4. Use `optimize` to test proposed strategies. Keep commands, budgets and
   the independent verifier under host control. Give the designer development
   feedback only. Select on development results and then run the holdout.
   Report a failed holdout without tuning on it.
5. Inspect `success_rate` and `cost_per_success` together. Include spending
   from unsuccessful attempts. State sample size and which prices were
   estimated. Record designer and decision calls separately.

Run `python -m rangers.recipes.harness_transfer` to exercise this procedure
offline with synthetic costs. The reported savings describe the fixture.

## Understand a run

| Signal | Interpretation |
| --- | --- |
| `run.achieved` and `run.failed_step` | Whether checks passed and which step stopped the run |
| `run.attempts` and `run.metrics.gate_calls` | Worker attempts versus verification commands |
| `run.duration` and `run.tokens` | Elapsed time and available token counts |
| `run.cost_usd` and `run.metrics.cost_source` | Cost and provenance. Preserve unknown amounts as unknown |
| `run.get("stop_reason")` | A budget or deadline stop can explain an incomplete task |

To cap admission, set both `Budget(max_cost=..., max_call_cost=...)`.
The initial reserve uses the larger of the per-call limit and fixed estimate.
This bounds dispatch decisions. Actual provider charges can differ.
For token estimates supply `Pricing` in USD per million tokens.

## Debug without rerunning a model

```bash
python -m rangers demo --trace run.json
python -m rangers explain run.json --json
```

Use a new trace filename. The explanation command validates a complete trace
and replays events offline. For a metrics JSONL file it summarizes the last
record. A successful CLI exit means the evidence was readable. Check
`achieved` separately. Save `run.metrics` for analysis and protect
`run.trace` because it can contain prompts, commands and outputs.
