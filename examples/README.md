# ranger examples

Runnable applications over `ranger`, organized by the job you want to do.
Install the package first (`pip install rangers`, or `pip install -e .[dev]`
from a clone). Every script is main-guarded, so importing it has no side
effects. Except for the scripts marked **0** calls below, all folders need
an authenticated harness CLI (opencode, codex, pi, claude or openhands)
and make real agent calls.

| Folder | Example | Use case | Calls |
|---|---|---|---:|
| [`getting-started/`](getting-started/) | `quickstart.py` | Core `search`, `summarize`, `do`, `write`, `ask` on a target project | several |
| | `model_discovery.py` | Discover models and make configured agent copies | 1 |
| [`code-work/`](code-work/) | `fix_failing_tests.py` | Repair a known test command; the command is a hard gate | <= 2 repair attempts |
| | `recoverable_change.py` | Explicit `snapshot(tag)` -> railed `do()` -> `rollback(tag)` on a red gate | 1 + gate |
| | `edit_one_file.py` | Make one bounded change to an existing file | 1 |
| | `simple_code_review.py` | One file -> focused read-only critique | 1 |
| | `review_before_merge.py` | Evidence report + independent critic for a local diff | 2 |
| | `draft_release_notes.py` | Git history -> exact Markdown release-note draft | 2 |
| | `extract_failing_tests.py` | `extract()` a failing suite into typed JSON rows (keyed `file`/`test_id`/`reason`) — no prose parsing | 1 |
| | `ship_fix.py` | The full repair tier composed: `fix()` -> `transform()` -> railed `commit()` | <= 2 repair rounds + transform |
| | `agentic_loop.py` | Search -> choose one work order -> do, for N passes | 3/pass |
| | `growth_loop.py` | Persona wish -> one goal -> acceptance gate -> log | ~5/cycle |
| | `async_loop.py` | The `until_async` twin composed with other awaited work; same honesty contract | <= 2 rounds + gate |
| | `par_map_loops.py` | Fan out independent bounded loops (until/resolve) via par_map's loop vocabulary | sum of loops |
| | `fleet_sizing.py` | Size a cgroup-limited fleet BEFORE launching it: safe concurrency ≈ memcg limit ÷ per-runner RSS (0 agent calls) | **0** |
| | `infra_resilience.py` | Issue-#72 recipe: classify failures via `ranger.is_infra_failure()` (infra vs substantive), pace infra retries on the documented schedule, skip only on 2 consecutive judged rejects, abort with a one-line machine-readable JSON marker (fake harness, 0 agent calls) | **0** |
| | `ontology_gate.py` | Work-in-a-project-ontology recipe: resolve goal terms against a registry, compile a competency question into a mechanical shell answer, `quote()` the registry before paying (tempdir project, 0 agent calls) | **0** |
| | `steps_harness.py` | Issue-#92 recipe: immutable `Step`(name, instruction, gate, max_iter) + `Harness` over a scripted agent — gate-first zero-cost pass, untrusted-evidence retry, budget exhaustion, downstream skip (tempdir project, 0 agent calls) | **0** |
| | `steps_replay.py` | Issue-#93 recipe: `run(agent, trace=[...])` records a harness run to a JSON file, `replay(events)` reproduces the outcome offline (no shell, no model, same control flow), and a tampered trace refuses with a `ValueError` naming the first bad event | **0** |
| [`monitoring/`](monitoring/) | `project_health.py` | Read-only test status, actionable risks, telemetry | 1 + gate |
| | `controls.py` | Gates, checks, bounded loops, stats, modes, skills, context | ~6 |
| | `cost_control.py` | `quote()` a run before paying, trim recall, read `agent.costs` | 2 + quote (free) |
| | `audit_trail.py` | Opt-in `run_log` JSONL audit: one honest record per completed run, gate and loop; verifies its own hash chain with `ranger.verify_chain` at exit | loop + gate |
| [`agent-reasoning/`](agent-reasoning/) | `research_and_plan.py` | Evidence-gathering agent scripts an AI writes for one task: research (search), plan(), red-teamed by second_opinion+challenge | ~5 |
| | `verify_claims.py` | Deep-research pass thin-wrapping agent.verify_claims(): verdict table, honest exit code | 1 + k checks |
| | `micro_task.py` | Micro-task resolver with the honest protocol: pre-flight, compound gate, tri-state report; `--attempt` switches until() to single-shot attempt() | 1-7 (attempt mode: 1-3) |
| [`multiagent/`](multiagent/) | `multi_agent.py` | Second opinion, review, refinement, challenge, debate | ~10 |
| | `board.py` | Opt-in shared board: attach two agents, each completed run posts a named row, later runs read it back as NOT-verified claims | 2 + quote (free) |
| [`backends/`](backends/) | `backends.py` | Same API over opencode/codex; backend registration | 1 |
| | `parallel_search.py` | Independent read-only lookups overlap via `par_map` | 3 |
| [`dummy/`](dummy/) | `mechanical_gates.py` | Deterministic `gate()` demo in a temporary project | **0** |

## Smallest useful recipes

```bash
# no model or login required
python examples/dummy/mechanical_gates.py

# one-file review; exits nonzero unless the critic approves
python examples/code-work/simple_code_review.py /path/to/project src/parser.py

# at most two repair attempts; the shell test command is the truth
python examples/code-work/fix_failing_tests.py /path/to/project "python -m pytest -q"

# the async until twin composed with other awaited work
python examples/code-work/async_loop.py /path/to/project "python -m pytest -q"

# fan out independent bounded loops; one honest result slot per loop
python examples/code-work/par_map_loops.py /path/to/project

# size a cgroup-limited fleet before launching it (0 agent calls)
python examples/code-work/fleet_sizing.py 1024 120

# the issue-#72 resiliency pattern, offline: infra vs substantive at
# wave scale; classify with ranger.is_infra_failure(), abort with a
# one-line JSON marker (0 agent calls — fake harness)
python examples/code-work/infra_resilience.py

# work in a project ontology: resolve the goal's words against the
# registry, answer a competency question mechanically, quote the
# registry before paying (0 agent calls)
python examples/code-work/ontology_gate.py

# bounded verification steps: gate first (free), untrusted-evidence
# retries, honest exhaustion, downstream steps skipped (0 agent calls)
python examples/code-work/steps_harness.py

# record a run's decisions to JSON, replay it offline (no shell, no
# model), and watch the tampered trace refuse
python examples/code-work/steps_replay.py

# independent read-only lookups overlapping via par_map
python examples/backends/parallel_search.py "where is usage documented"

# read-only test status + three actionable risks
python examples/monitoring/project_health.py /path/to/project "python -m pytest -q"

# an AI agent's pre-work research: evidence -> red-teamed plan
python examples/agent-reasoning/research_and_plan.py /path/to/project "fix the flaky upload test"

# two agents share one board: completed reports flow between them
# as NOT-verified claims, by the caller's explicit act alone
python examples/multiagent/board.py /path/to/project

# ground your beliefs: verify claims about a topic, mechanically
python examples/agent-reasoning/verify_claims.py /path/to/project "the config parser handles errors"

# price a run before paying for it; the quote itself costs zero tokens
python examples/monitoring/cost_control.py /path/to/project

# durable evidence of WHAT ran: the opt-in JSONL run audit trail —
# and its hash chain, verified with ranger.verify_chain at exit
python examples/monitoring/audit_trail.py /path/to/project
```

Examples deliberately use only shipped API — anything marked planned in
[`docs/commands.md`](../docs/commands.md) is absent. The test suite imports
every script recursively to keep that promise true.
