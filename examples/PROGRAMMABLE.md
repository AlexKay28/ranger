# Ranger examples

**Model transfer experiment** — run `python3 -m examples.harness_transfer`
from the checkout. [The example](../rangers/recipes/harness_transfer.py) simulates
a designer improving a worker's method from development failures. A separate
verifier checks the selected worker on unseen input. Prices and responses
are fixtures. See [agent and cost accounting](../docs/PROGRAMMABLE.md#agent-systems-goals-and-telemetry).

**Portable workflow** — run `python3 -m examples.portable_workflow`.
[The source](../rangers/recipes/workflow.py) shows how two dependent
workers reuse an agent bundle and verify saved work in a second session.

**Decision model** — run `python3 -m rangers.recipes.decider` to see
[a scripted router](../rangers/recipes/decider.py) choose between worker
repair and human review. Python verifies the repaired invoice.

## Start here

For a single standalone script run `python3 -m rangers demo --source` from
the checkout. Run it immediately with `python3 -m rangers demo`. The
[agent skill](../rangers/SKILL.md) explains how to adapt it.

From the repository root, run these modules in order. All four run offline
by default. The first three use the same invoice so you can change one
part of the harness at a time.

| Run | What to watch for |
|---|---|
| [`python3 -m examples.verified_invoice`](verified_invoice.py) | A Python check catches a wrong total and the worker repairs it. |
| [`python3 -m examples.approval_queue`](approval_queue.py) | The host pauses, restores a trace and authorizes one goal. |
| [`python3 -m examples.evaluate_gates`](evaluate_gates.py) | Seven labeled artifacts reveal which check accepts bad answers. |
| [`python3 -m examples.programmable_harness`](programmable_harness.py) | Compare two attempt budgets and replay the recorded decisions. |

Read [How to build a Ranger harness](../docs/METHODOLOGY.md) for the design
choices, live CLI options and a checklist for diagnosing failures.

## Practice harness engineering

Run these from the checkout with `python3 -m examples.NAME`. Each uses local
fixtures. The approval example also accepts an interactive flag.

| Module | Experiment |
|---|---|
| [repair_repository](repair_repository.py) | Repair a small Python project, then catch a regression with a broader test. |
| [regression_guard](../rangers/recipes/regression_guard.py) | See a final check reject a broken configuration. |
| [budget_controller](budget_controller.py) | Cap attempts and time, then simulate a fixed-price spending limit using a versioned trace. |
| [resume_after_failure](resume_after_failure.py) | Restore progress after a completed goal without executing it twice. |
| [approval_queue --interactive](approval_queue.py) | Allow or deny one proposed action on the terminal. |
| [verified_extraction](verified_extraction.py) | Reject an unsupported field value before publishing a JSON artifact. |
| [model_escalation](model_escalation.py) | Escalate only if the first worker fails verification. |
| [compare_harnesses](compare_harnesses.py) | Run two strategies on identical fixtures and inspect measured success and call counts. |

## Live examples

Run `python3 -m pip install -e .` from the repository root and configure
your backend CLI. These examples make real calls, can change files and
may incur charges.

| Example | What it shows | Agent runs |
|---|---|---|
| `quickstart.py` | A minimal module-level script: search → ask → do → gate | yes, several |
| `model_discovery.py` | `Ranger.models()` discovery, `with_config()` copies, per-call overrides | one, tiny |
| `agentic_loop.py` | A plain Python loop: search → ask for one step → do, repeated N passes | yes, 2 per pass |
| `controls.py` | The control surface: `gate`, `check`, explicit Python loops, stats telemetry, `mode`/`effort`, skills grants, context compaction | yes, ~6 |
| `backends.py` | Same API, different harness: `Ranger(backend="codex")` and the `register_backend` extension point | yes, 1 |
| `multi_agent.py` | `review` and plain-Python recipes for bounded build-review-fix loops, second opinions, challenges, and debates | yes, ~8 |
| `growth_loop.py` | The project-growth loop on any repo: personas wish → pick ONE goal → frozen contract → implement → goal check **and full test suite** → append-only log | yes, ~5 per cycle |

```bash
cd /path/to/some/project && python /path/to/ranger/examples/quickstart.py
python model_discovery.py
cd /path/to/some/project && python /path/to/ranger/examples/agentic_loop.py "clean up this repo" 2
python growth_loop.py /path/to/some/project 3
```

They deliberately use **only shipped API**, documented in
[`docs/PROGRAMMABLE.md`](../docs/PROGRAMMABLE.md).

Importing any example is side-effect-free (agent runs live behind
`if __name__ == "__main__"`), which is how the test suite can import-check
them without spawning opencode.

### Supervise an invoice repair offline

Run `python3 -m rangers.recipes.supervised --output plain` and follow
the checker feedback through a failed draft and verified second attempt.
Use `--output jsonl` for events on stderr. Read the
[source](../rangers/recipes/supervised.py) and [Codex setup](../docs/PROGRAMMABLE.md#supervise-a-running-agent).
