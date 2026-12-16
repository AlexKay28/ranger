# Programmable harness API

Use `import rangers` for this API. Both packages ship in the same distribution.
The existing [ranger API](API.md) retains its callable gates, session controls,
async methods, and independent backend registry. Use one API consistently
within a workflow. The two Ranger classes have different gate return types
and are not interchangeable. This preview ships in rangers 0.13.0 and later.

## Discover the API locally

From the checkout run `python -m rangers` for help. The [programmable
skill](../rangers/SKILL.md) is bundled as package data in builds from this
source. Use `python -m rangers skill` to read it, `python -m rangers api --json`
for installed signatures and `python -m rangers demo --source` to obtain
a complete offline example. The PyPI 0.13.0 wheel lacks these commands.

### Read or export the skill

With rangers 0.16.0 or later, `python -m rangers skill --topic harness` prints the
repair guide. Use `decisions`, `workflows` or `evaluation` for the other
guides. The 0.15.0 wheel contains the earlier single-file skill.

Run `python -m rangers skill --install ./export` to
create a standalone `export/rangers/` with only the skill and its references.
Use this directory for registry publication. The Python package directory
also contains runtime code. To compare an older installation, export to
a fresh directory and review the differences before replacing local edits.

## Agent systems, goals and telemetry

Use a powerful model or an engineer to develop a procedure. Save that
procedure as a versioned Python harness. Then run the same harness with
different workers and compare their independently verified outcomes.
The procedure transfers instructions and checks. It does not change model
weights or guarantee that a lighter worker will succeed.

```python
import os
from rangers import Agent, Budget, Goal, Harness

worker = Agent(
    model=os.environ["WORKER_MODEL"], backend="codex",
    system="Work only on the parser. Keep tests unchanged.", effort="medium",
)
goal = Goal("Handle blank lines without dropping valid rows",
            checks=["python -m pytest -q tests/test_parser.py", "python -m pytest -q"])
pipeline = Harness(
    strategy="Reproduce the failing input, make the smallest fix, then check edge cases.",
    version="parser-v2",
    budget=Budget(max_attempts=3, max_seconds=300, max_cost=1.50, max_call_cost=0.50),
)
run = pipeline.run(worker, goal, log_path="run-metrics.jsonl")
print(run.achieved, run.attempts, run.duration, run.cost_usd, run.metrics.cost_source)
print(run.tokens, run.metrics.recovered_steps)
```

This example uses real backend credentials, shell permissions and the
current directory. Set `WORKER_MODEL` to an available model ID. Dollar
values illustrate admission policy. Choose limits appropriate to your
provider. The log path is relative to the Python host. Keep it outside
the worker's write access when record integrity matters.

### Decide which action to take

`rangers.Decider(model, *, backend="opencode", system="", timeout=60, effort="medium", pricing=None, estimated_call_usd=None)`
lets a separate model choose from labels supplied by Python. The model ID is
passed to the backend you configure. Here JEV is a scripted example label.

```python
from rangers import Decider, ScriptedBackend

router = Decider("JEV", backend=ScriptedBackend(["review"]))
decision = router.decide("Which action comes next?", ["retry", "review"],
                         evidence={"attempts": 2, "exit_code": 1})
assert decision.choice == "review"
print(decision.metrics.cost_source)
```

Pass at least two distinct, printable labels and JSON-compatible evidence.
Each call uses a fresh worker, disables automatic retries and sets `auto=False`.
Codex uses read-only mode. Other adapters may still have tools or write access.
Only send evidence the backend may read. After trimming surrounding whitespace,
the answer must match one label exactly. Catch `RangerProtocolError` on an
invalid reply. Backend errors propagate. Inspect `error.metrics` on a failed
dispatch or invalid reply.

Use `decision.choice` to select an action defined in your code. Keep goal
verification independent. Account for `decision.cost_usd` separately from
the worker's budget and run metrics. Unknown cost is `None`.
Run `python -m rangers.recipes.decider` for the offline invoice example.

### Portable agents and persistent goals

Run `python -m rangers.recipes.workflow` for a complete offline example.
Use `rangers examples workflow` to print its standalone source.

```python
from rangers import Agent, AgentBundle, Budget, Goal, Harness, Job, Workflow, discover_backends

bundle = AgentBundle(Agent("designer", system="Preserve the tests."),
                     skills={"Currency": "Use integer cents."})
bundle.save("worker.json")
Goal("Write a total in cents", ["grep -qx 375 total"]).save("total.json")
```

- `rangers.AgentBundle(agent, skills)` stores a named backend, settings and
  Markdown text. Read files yourself with `Path.read_text()` when needed.
  Keep credentials out of instructions. Bind the local working directory and
  any scripted backend after loading. Skills are appended to the system text
  in insertion order. The worker receives that text in its prompt.
- `rangers.Goal.save(path)` and `rangers.Goal.load(path)` persist the objective
  and checks. Both kinds of document use versioned JSON and exclusive creation.
  Loading runs no commands. Review documents before use and store trusted
  checks outside worker write access. Running a goal executes its shell commands.
- `rangers.discover_backends(require_cost=False, effort=None)` inspects PATH
  and registered adapters. Use `require_cost=True` to select adapters that
  parse reported USD when present. Use `effort="low"` or `"high"` to require
  an explicit CLI setting. Check `available` separately. Custom adapters can
  declare class attributes `executable`, `reports_cost` and `cli_efforts`.
  Missing executable metadata yields unknown availability. Discovery makes
  no claims about installed versions, authentication or model access.

### Dependent jobs

In a fresh session with the same workspace, load the reviewed files and
configure two workers. This example only prepares and inspects a workflow.

```python
from rangers import AgentBundle, Budget, Goal, Harness, Job, Workflow

template = AgentBundle.load("worker.json")
writer = template.bind(model="writer", cwd=".")
reviewer = template.bind(model="reviewer", cwd=".")
method = Harness(budget=Budget(max_attempts=2, max_seconds=60))
publish = Goal("Make a receipt from total", ["grep -qx 'Total 375 cents' receipt"])
workflow = Workflow(
    Job("calculate", writer, method, Goal.load("total.json")),
    Job("publish", reviewer, method, publish, depends_on=["calculate"]),
)
print(workflow.preflight())
```

`rangers.Job(name, agent, harness, goal, depends_on=())` connects one worker
to a verified objective. Pass artifacts via explicit files in a shared workspace.
`rangers.Workflow(*jobs)` rejects missing dependencies, cycles and duplicate
names. It runs jobs sequentially in dependency order. A failed result blocks
descendants while independent branches continue. Backend exceptions propagate.

After configuring real model IDs, use `report = workflow.run(log_path="runs.jsonl")`.
Inspect `report.runs` for job results, `report.blocked` for skipped jobs and
`report.checks` for the final verification of successful jobs. The log gets
one metrics record per dispatched job. Final verification repeats goal and
final checks with zero worker attempts and a separate timeout per job.
Use repeatable checks. Later edits can invalidate an earlier success.
Check `report.achieved` and `report.cost_usd` together. Unknown charges
propagate to the total. Inspect each run's metrics for cost provenance.

Each invocation gives every job a fresh budget. Reopening a saved goal
rechecks current files and skips already satisfied work where the initial
gates pass. It does not restore chat history, in-flight actions or prior spending.

### Compare workers before a run

Use `pipeline.preflight(worker, goal)` before `pipeline.run(worker, goal)`.
For a harness with explicit steps you can omit the goal. The report is a
JSON-compatible dictionary. It runs no commands and consumes no scripted
responses. Try `python -m rangers.recipes.preflight` offline.

- Compare `plan_hash` with the other worker and later with `run.metrics.plan_hash`.
  It identifies the bound plan. Worker settings and workspace contents are separate.
- `system_delivery` and `effort_delivery` describe how Ranger sends instructions.
  An empty effort list leaves the backend default in effect. A prompt cannot
  enforce permissions. Verification runs in the host shell.
- `cost_priority` lists possible accounting sources in order. Check actual
  `run.metrics.cost_source` after execution. Missing prices can leave costs unknown.
- `first_call_blocked_by` lists attempt or cost limits preventing a worker call.
  An initial check can still pass. With a cost cap, `reservation_usd` is the larger
  of the per-call reserve and the worker's fixed estimate. Actual charges can differ.
- Review `warnings` for unknown adapters or absent cost data. This static report
  leaves CLI availability, authentication and model support unchecked.

The idea of making adapter differences visible comes from
[Yoke's capability reports](https://github.com/AlmanacCode/Yoke#no-pretending).

### Contracts

- `rangers.Agent(model, system="", backend="opencode", effort="medium", cwd=None, timeout=600, auto=True, pricing=None, estimated_call_usd=None)`
  describes a worker. Ranger creates a fresh stats-enabled instance per
  run. The system text is a prompt prefix, without privileged provider
  roles or access enforcement. A supplied scripted backend remains stateful.
- `rangers.Goal(description, checks)` requires one or more trusted, repeatable
  shell commands. With a step-free `Harness(budget=...)`, each goal check
  guides repairs. With explicit steps, the description accompanies every
  step and goal checks run at the end. Both modes repeat all goal checks
  after the last edit. A green check only establishes its own assertions.
- `rangers.Budget(max_attempts=3, max_seconds=None, max_cost=None, max_call_cost=None)`
  replaces individual harness limits. A USD cap requires a positive
  per-call reservation. Before each dispatch Ranger checks whether another
  reservation fits, using the higher of the reservation and any fixed
  call estimate. A rejection ends the run with `stop_reason="max_cost"`.
  Reported charges replace reservations. Estimated or unknown charges
  debit at least the reservation. `budget_debit_usd` is separate from cost.
  The CLI may spend more than assumed within one call. Ranger flags
  `over_budget`, prevents more calls and excludes overruns from selection.
  Provider-enforced spending controls are needed for a hard billing cap.
  Monetary admission is available through `run()` only.
- `rangers.Pricing(input, output, cached_input=None)` specifies estimated USD
  per million tokens. Codex input includes cached reads. OpenCode input
  counts ordinary input, cache reads and writes, with writes priced at
  the ordinary rate. Reasoning tokens are tracked separately and never
  added a second time. Cost priority is backend-reported USD, then a token
  estimate, then optional `estimated_call_usd`. Unavailable totals are null.
  An unpriced scripted worker has zero inference cost. A fixed estimate
  on a scripted worker simulates a price for experiments.

### Run evidence

Use `run.metrics` for JSON export, or pass `log_path` to append one JSON
line per run. It records run ID, version, effective plan hash, worker
identity and system hash, latency, success, retries, failed checks,
recovered steps, tokens, throughput, observed tool and model calls, and
cost provenance. Each entry in `actions` describes one dispatch. A goal
can issue several model requests. Unsupported provider counters stay
null. On execution errors inspect `exc.metrics` and the optional log.
The compact log excludes prompts, reports and gate output. Treat step
names, IDs and configuration labels as potentially sensitive.

`run.trace` contains raw events and the bound plan. For a goal-based run
use `pipeline.for_goal(goal).replay_trace(run.trace)`. Keep traces private.
Metrics are attached as attributes to preserve the existing result mapping
and bare-event replay contract. `json.dumps(run)` alone omits those attributes.

### Compare and improve

`rangers.evaluate(harnesses, tasks, repetitions=1, agents=...)` evaluates
every named Harness × Agent pair. Supply named Agent instances or factories
taking a new workspace Path and returning an Agent. Use a factory for a
stateful scripted backend. Task specifications add `checks` to the ordinary
evaluation format below. The host calls `verify(path)` after the first goal
and at completion. A pass requires successful harness completion, independent
verification and no errors. Use a read-only verifier that returns a bool even
when an expected artifact is missing.

`report.best(min_success_rate=0.98, minimize="cost_per_success", reported_only=False)`
chooses an eligible configuration, or returns None. Cost per success divides
**all run costs including failures** by verified successes. Unknown prices
disqualify a cost ranking. Set `reported_only=True` to exclude estimates and
simulations. Other objectives are `mean_elapsed_seconds` and `mean_goal_calls`.
`report.feedback()` returns summaries and difficult cases without prompts or
exception text. Use `report.runs` for the detailed records.

`rangers.optimize(harnesses, *, agents, tasks, holdout, propose, rounds=1,
repetitions=1, min_success_rate=1.0, minimize="cost_per_success", reported_only=False)`
calls `propose(feedback)` for new named harnesses, evaluates additions on
development tasks, freezes the best eligible pair and runs only that pair
on the holdout. The report exposes `development`, `selected`, `holdout`
and `passed`. No winner means no holdout run. A failed holdout never causes
reselection. Use distinct task names and genuinely unseen inputs. Budgets
apply per run. Designer calls inside your callback are outside those budgets
and should be accounted separately. Only trusted Python code should generate
commands. Restrict model suggestions to reviewed strategy text.

Run [the offline transfer experiment](../rangers/recipes/harness_transfer.py) with
`python3 -m examples.harness_transfer`. The two model labels and prices
are synthetic. Measure real savings with repeated live runs on representative
tasks before adopting a configuration.

## Programmable harnesses

`rangers.Step(name, instruction, gate, max_iter=3)` specifies a named task,
a trusted local shell command and a nonnegative integer goal budget.
`rangers.Harness(*steps, final_checks=(), max_attempts=None, total_timeout=None)` takes one or more ordered steps with unique names.
Use nonblank strings. Reuse a definition across workspaces or model settings.

- `plan()` returns JSON-compatible `steps` and `max_attempts` without executing
  anything. The bound counts Ranger goal calls. Each CLI may make multiple
  model requests. Timeouts apply separately to each command.
- `run(agent)` calls `agent.gate(command)` before work and after each goal.
  Only exit code zero advances to the next step. A timeout counts as a
  failed check. Each attempt receives the step instruction and latest
  failure evidence through `agent.goal(instruction, memory=False, retries=0)`.
  This disables Ranger transcript recall, recording and automatic retries.
  The workspace persists across attempts. No rollback occurs.
- The returned `Result` contains `achieved`, total goal calls in `iterations`,
  `failed_step` (or `None` on success), and ordered `events`. Exhaustion stops
  later steps. Execution exceptions propagate.
- `replay(events)` applies the same decision logic to recorded inputs offline.
  It raises `ValueError` on missing, extra, malformed or divergent events.
  It checks the executed path only. Unused budget or unvisited steps can
  change without affecting that path. Replay cannot establish whether the
  workspace passes today or predict what another model would do.

Each event contains `step`, `kind` and `attempt`. Gate events record `command`,
`code` (null on timeout) and `output` with the number of completed attempts,
starting at zero. Goal events record the one-based attempt, `instruction`
passed to the worker and its `report`. Save with `json.dumps(result.events)`.
Keep traces private. They may include source text, secrets and command output.
Choose trusted gates and avoid printing sensitive data because failure output
is forwarded to the worker. Gates run with the Python process's permissions.

For a custom worker, implement the two methods above. Return an object with
`code` and `output` from `gate` and a string from `goal`. The
[offline example](../examples/programmable_harness.py) overrides only `goal`.

### Final acceptance and global budgets

```python
from rangers import Harness, Ranger, Step

pipeline = Harness(
    Step("parser", "Handle blank lines", "python -m pytest -q tests/test_parser.py", 2),
    Step("format", "Fix formatting", "ruff format --check .", 2),
    final_checks=["python -m pytest -q", "ruff format --check ."],
    max_attempts=3,
    total_timeout=300,
)
result = pipeline.run(Ranger(timeout=90))
if not result:
    print(result.failed_step, result.get("stop_reason"), result.events[-1])
```

- `final_checks` run after all steps, in order, until the first failure.
  They receive no repair attempts. Use read-only checks so later checks
  cannot undo earlier results. An unsuccessful check sets `failed_step` to
  `final_check:1`, `final_check:2` and so on. With no final checks, success
  means each step passed when visited.
- `max_attempts` caps the total number of goals across steps. Checks still
  run at zero remaining attempts. The plan reports the effective cap.
- `total_timeout` sets a monotonic deadline for a live run. Ranger caps each
  command to the smaller of the remaining budget and the worker timeout.
  Custom workers used with a deadline must accept `timeout=` on both methods.
  An in-process callback must cooperate with timeouts. Ranger cannot preempt
  arbitrary Python or guarantee that cleanup finishes before the deadline.
- Inspect `result.get("stop_reason")` for `max_attempts` or `total_timeout`
  when a global limit terminates execution. A deadline event identifies the
  pending action and whether it started. Normal step exhaustion is reported
  by `failed_step`. A shorter worker timeout can still raise `RangerTimeout`
  on a goal. There is no automatic rollback.
- Boolean conversion of a `Result` follows `achieved` for harnesses and loops,
  or `passed` for reviews. For other results normal dictionary truthiness applies.

### Incremental execution and versioned traces

Use `state = pipeline.start()` for a long-running host. Call
`request = state.next_action()`, execute it, then call `state.advance(event)`
with the request and outcome fields shown below. This consumes one event at
a time. Invalid events raise `ValueError` without consuming the request.
`state.result` is `None` while pending. Test `state.result is not None`
to distinguish completion from success. The host enforces timeouts on
external actions. A new state starts a fresh clock, so store a separate
absolute deadline for cross-process recovery.

```python
import json

trace = pipeline.trace(result, metadata={"revision": "example", "backend": "codex"})
restored = pipeline.replay_trace(json.loads(json.dumps(trace)))
assert restored == result
```

The envelope stores schema version 1, the complete effective plan, run ID,
elapsed seconds when known, JSON metadata and events. Replay rejects an
unsupported schema or changed plan, including unvisited steps. Choose
metadata explicitly. Treat all traces as sensitive and use trusted storage.
Replay validates consistency, not authenticity. For checkpoints between
actions see [resume_after_failure.py](../examples/resume_after_failure.py).

### Drive one action at a time

`next_action(events=())` validates the recorded prefix and returns a fresh
JSON-compatible request. It executes nothing. A host can pause, authorize
the request, choose a worker, or persist the trace after each action.

```python
from rangers import Harness, Ranger, Step

worker = Ranger(cwd=".")
pipeline = Harness(Step("test", "Fix the tests", "python -m pytest -q", 2))
events = []
while (request := pipeline.next_action(events)) is not None:
    if request["kind"] == "gate":
        check = worker.gate(request["command"])
        events.append(dict(request, code=check.code, output=check.output))
    else:
        report = worker.goal(request["instruction"], memory=False, retries=0)
        events.append(dict(request, report=report))
result = pipeline.replay(events)
```

`None` means the run ended, including exhaustion. Read `result.achieved` to
distinguish the outcomes. Each call scans the prefix again. Prefer `run` for
long uninterrupted runs. The host owns the workspace and must prevent
duplicate execution when resuming. Use trusted records because replay checks
consistency and cannot authenticate the recorded outcomes.

## Scripted workers and evaluation

`rangers.ScriptedBackend(responses)` consumes one string or callback per goal
or other model call, in order. Callbacks take the full prompt and return a
string. No CLI is spawned for inference. Shell gates still execute normally.
The instance records prompts and is stateful. Pass a new instance for a
fresh queue when using `with_config`. Running out raises `RangerHarnessError`.
File attachments are unsupported. Use trusted Python callbacks.

```python
from rangers import Ranger, ScriptedBackend

backend = ScriptedBackend(["YES", lambda prompt: "recorded"])
worker = Ranger(backend=backend)
assert worker.check("Is the fixture ready?")
assert worker.ask("Continue") == "recorded"
assert len(backend.prompts) == 2
```

`rangers.evaluate(harnesses, tasks, repetitions=1)` compares a mapping of
named Python workflows against a mapping of named task specifications. A task
has a nonblank `instruction`, an optional `setup(path)`, and a required
`verify(path)` returning a bool. Each repetition has a fresh temporary
directory. A workflow receives `task.name`, `task.instruction`, `task.cwd`
and `task.check()`. Call the latter immediately after the first attempt for
first-pass measurement. The evaluator always independently checks the final
workspace after the workflow, even if the workflow raises. It records errors
by stage. An error prevents a pass.

Workflows can return a mapping with measured `goal_calls` and `model_calls`.
The JSON-compatible report contains `runs` and `summaries` with success rates,
mean elapsed seconds, mean calls and observation counts. Missing measurements
remain null. Goal counts and model requests can differ. This is a local
runner for trusted callables, with no sandbox or automatic spending limit.
See [compare_harnesses.py](../examples/compare_harnesses.py).

## Installation & requirements

```bash
pip install -e .          # or: pip install .
```

Requires a harness CLI on PATH: [opencode](https://opencode.ai) (the
default backend) and/or [codex](https://github.com/openai/codex) — opencode
is only needed if you actually use the default backend. On a distro-pegged
pip (e.g. 22.x) an editable install can fail with "build backend is missing
the build_editable hook" — fix the tool, not the package:
`pip install -U pip`, then retry.

## Environment variables

| Variable | Effect |
|---|---|
| `RANGER_MODEL` | Default model when `Ranger(model=...)` is not given. Priority: explicit `model=` argument → `RANGER_MODEL` → package `DEFAULT_MODEL` (`openrouter/anthropic/claude-sonnet-4.5`). |
| `NO_COLOR` | Disables terminal colors in the live progress UI (UI is on stderr only). |

Operational detail: `opencode run` resolves its working directory from the
`PWD` environment variable, not merely from the process cwd — ranger sets
`PWD` on every run when `cwd` is provided, so files reliably land where you
pointed the agent.

## Child process environment

Each harness child inherits `os.environ`, including any secrets present in
that environment. When `agent.cwd` is set, ranger gives the child
`PWD=agent.cwd`. The `env` setting is an overlay: its values replace or add
to inherited environment values rather than replacing the inherited
environment wholesale.

## Module attributes

| Name | Kind | Meaning |
|---|---|---|
| `rangers.Ranger` | class | The agent class (below). |
| `rangers.Result` | class | A `dict` whose result keys are also readable as attributes; missing keys raise `AttributeError`. |
| `rangers.RangerError` | exception | Base class for Ranger operation failures. |
| `rangers.RangerTimeout` | exception | A harness operation exceeded its timeout. |
| `rangers.RangerHarnessError` | exception | The harness CLI was unavailable or failed unexpectedly. |
| `rangers.DEFAULT_MODEL` | str | Package-default model ID (opencode backend). |
| `rangers.default` | `Ranger \| None` | Lazily created default agent used by the module-level verbs. Assign a configured `Ranger`, such as `rangers.default = rangers.Ranger(model="...")`, before calling a verb to replace it. |
| `rangers.goal(instruction)` | function | Work on an instruction with the default agent. |
| `rangers.loop(instruction, gate, max_iter=3)` | function | Repeat work until a shell command succeeds or the attempt budget is exhausted. |
| `rangers.ask(prompt)` | function | Call `rangers.default.ask(prompt)`, creating `Ranger()` on first use. |
| `rangers.do(goal)` | function | Call `rangers.default.do(goal)`. |
| `rangers.check(condition)` | function | Call `rangers.default.check(condition)`. |
| `rangers.gate(command)` | function | Call `rangers.default.gate(command)`. |
| `rangers.items(question)` | function | Call `rangers.default.items(question)`. |
| `rangers.choose(question, options)` | function | Call `rangers.default.choose(question, options)`. |
| `rangers.write(task, path=None)` | function | Call `rangers.default.write(task, path)`. |
| `rangers.search(goal)` | function | Call `rangers.default.search(goal)`. |
| `rangers.summarize(file)` | function | Call `rangers.default.summarize(file)`. |
| `rangers.backends()` | function | Sorted names of all registered harness backends. |
| `rangers.register_backend(name, cls)` | function | Register a custom harness adapter — see Backends below. |

`__version__` is available as `rangers.__version__` but is not part of the
supported import surface.

Design backbone: [PARADIGM.md](PARADIGM.md) — the agent is a function call;
Python owns the loop.

---

## Ranger constructor — all settings

```python
rangers.Ranger(
    model=None,            # str | None — opencode model id "provider/model"
    cwd=None,              # str | Path — agent working directory
    timeout=600.0,         # seconds; RangerError on expiry
    retries=0,             # retry only RangerTimeout/RangerHarnessError
    env=None,              # overlay inherited os.environ for child process
    auto=True,             # auto-approve tool permissions
    mode=None,             # named opencode agent: "build"/"plan"/"general"/custom
    title=None,            # run title for opencode
    pretty=True,           # live wizard-style UI on stderr
    memory=True,           # record + recall conversation context
    history_limit=None,    # optional retained conversation pairs
    memory_budget=20000,   # recall cap in characters
    skills=None,           # allow-list: md files/dirs via --file, prose grants
    effort="medium",       # "low" | "medium" | "high" depth directive
    stats=False,           # JSON-mode runs; telemetry in agent.last
)
```

### Per-run settings, at a glance

| Setting | Default | Meaning |
|---|---|---|
| `model` | `RANGER_MODEL` env → `DEFAULT_MODEL` | opencode model id, "provider/model" |
| `cwd` | `None` (process cwd) | agent working directory (also drives the `PWD` fix) |
| `timeout` | `600.0` | seconds before `RangerError` |
| `retries` | `0` | retry only `RangerTimeout` and `RangerHarnessError` |
| `env` | `None` | overlays inherited `os.environ` for the child process |
| `auto` | `True` | auto-approve tool permissions (headless-friendliness) |
| `mode` | `None` | named opencode agent ("build", "plan", "general", custom) |
| `title` | `None` | run title for opencode |
| `pretty` | `True` | live wizard UI on stderr (auto-off outside TTY) |
| `memory` | `True` | record + recall conversation context |
| `memory_budget` | `20000` | recall cap in characters |
| `skills` | `None` | allow-list: files/dirs via `--file`, prose as grants |
| `effort` | `"medium"` | "low"/"medium"/"high" depth directive |
| `stats` | `False` | JSON-mode runs + telemetry in `agent.last` |
| `backend` | `"opencode"` | which harness to drive — see Backends below |

### Per-call overrides

Every command method (`ask`, `summarize`, `write`, `do`, `search`, `check`,
`choose`, `items`) accepts any of the run settings above as a keyword, applying it to
that single call only — **except `cwd`**, which is agent identity and is
constructor/`with_config`-only. Unknown keywords raise `TypeError`
immediately — typos fail loudly, never silently. Priority rules:

- Per-call value beats constructor value.
- Model: per-call `model=` → constructor `model=` → `RANGER_MODEL` env →
  package default **resolved per effective backend** (a per-call
  `backend=` switch never inherits the other backend's default; codex
  without an explicit model uses its own `config.toml` default and passes
  no `-m` at all). Passing `model=None` clears an explicit selection for
  that call and falls back to the environment or backend default.
- Agent selection: per-call `mode=` → constructor `mode=`.
- `effort="high"` requests deep reasoning from the selected backend; `effort`
  ∈ {low, medium, high} — anything else raises
  (`ValueError` at construction, `TypeError` per-call).
- **Fact commands run pure**: `check`, `choose`, `items`, `search` and `summarize`
  skip history recall — a verdict is about the repo, not the chat.

Harness sessions are never resumed. To continue a dialogue, use the visible
`agent.context`; for a deliberate one-off handoff, include prior output in the
next prompt.

`history_limit` is a constructor or configured-copy option. After each recorded
call, retain up to twice this count of messages. Zero retains none after a
recorded call. The default `None` is unlimited. `memory_budget` separately
controls recall size. Empty compaction responses raise `rangers.RangerProtocolError`
and preserve the previous history. This subclass of `RangerHarnessError` also
reports invalid structured CLI output, including incomplete Codex turns.

### `with_config(**overrides) -> Ranger`

Returns a **copy** of the agent with settings overridden (the original is
untouched). Accepts every constructor run-setting plus `cwd` (normalized to
an absolute path; `cwd=None` restores the process-cwd default) and
`memory_budget`. Unknown keys raise `TypeError`. The copy takes a
**snapshot** of `context` and `last` — the two agents' histories diverge
from the copy point on. The copy also owns its `env` and `skills` containers.

    smart = rangers.Ranger(model="…sonnet…")
    fast = smart.with_config(model="…flash…", mode="build")

---

## Commands

### `goal(instruction, **ov) -> str`

Send an instruction to the agent and return its report. It accepts the same
per-call settings as `ask()`.

### `loop(instruction, gate, max_iter=3, **ov) -> Result`

Run the shell command `gate` before work and after each attempt. While it
fails, call `goal()` with the instruction and the gate output, up to
`max_iter` times. Returns `achieved`, `iterations`, `code`, `output`, and
`reports`. A gate that passes initially returns zero iterations; an exhausted
budget returns `achieved=False`. Agent failures raise as usual. The gate runs
with the agent's configured cwd, environment and timeout. Per-call `env` and
`timeout` overrides apply to both the gate and the agent attempts.
Unknown run options and invalid backend, effort, timeout, retries, or memory budget values are
rejected before the first gate runs, including when `max_iter=0`.

All commands below are also available as module-level verbs: for example,
`rangers.ask(prompt)` delegates to `rangers.default.ask(prompt)`. Import them
for pseudocode-like scripts: `from rangers import ask, do, check, gate, items,
choose, write, search, summarize`.

Commands are synchronous function calls: they return a typed value or raise a
Ranger exception. Compose calls and control flow in ordinary Python; ranger
does not provide a streaming or chat runtime. Keep plan → act → verify loops
visible, for example:

```python
while not (tests := rangers.gate("python -m pytest -q")):
    rangers.do(f"make the failing tests pass:\n{tests.output}")
```

### Non-goals

- No remote-agent management: ranger runs one agent on one machine, in real
  time. Coordinate agents, queues, or remote execution in the surrounding
  Python application.

### `ask(prompt, **ov) -> str`

Raw prompt in, raw answer out. The escape hatch all other commands build on.

### `summarize(file, **ov) -> str`

Reads a file (path may be absolute or relative) and returns a concise
summary. **Relative paths resolve against the agent's `cwd`, never the
Python process's.**

### `write(task, path=None, *, validate=None, **ov) -> str`

Return the requested file path or a generated Markdown path in the agent
working directory. Existing files and validated outputs use a fresh sibling
file. Ranger checks that it is a regular file, runs the optional
`validate(candidate_path)` callback and only replaces the destination on
success. A validator must return exactly `True`. A missing artifact, a symlink
or failed validation raises `RangerError`. Callback exceptions propagate.
A backend with filesystem access can still modify other paths directly.
See [verified_extraction.py](../examples/verified_extraction.py).

### `do(goal, **ov) -> str`

Free-roaming filesystem work: the agent may create/edit/delete files and
run shell commands in its cwd, then reports what it did, which files
changed, and what failed. This is "run it like from the CLI".

### `search(goal, **ov) -> str`

Read-only codebase search (grep/glob over the working directory). Returns a
multiline `file:line` report. The prompt forbids code changes. **Local
files only — the prompt contract steers away from web tools; there is no
technical wall.** For web work, use `ask()` with an explicit web-research
prompt.

### `check(condition, *, strict=True, **ov) -> bool`

The first line must contain only YES or NO, ignoring case and whitespace.
One evidence line may follow. An invalid reply raises `RangerProtocolError`.
Use `strict=False` only for compatibility with the earlier parser, which can
interpret conversational prose as a verdict. Neither mode proves that the
model actually verified the condition. Use a gate for mechanical checks.

### `choose(question, options, **ov) -> str`

Exact case-insensitive options take precedence. As a fallback Ranger strips
surrounding whitespace, quotes, and backticks plus one trailing period from the
agent reply, then matches an option exactly except for case. Other punctuation
or explanation makes it a non-match. ranger returns the original option string.
Any non-match raises `RangerError`; it never guesses. `options` must be
non-empty strings unique ignoring case. This is a pure query: recalled history
is skipped.

### `items(question, **ov) -> list[str]`

Returns short strings for a fact-style list question. The agent replies with one
item per `- `-prefixed line; ranger parses those non-empty lines, and no parsed
lines returns `[]`. This is a pure query: recalled history is skipped.

### `gate(command, timeout=None) -> result`

Ranger merges stdout and stderr at the source, spools the output to a
temporary file, and reads only the tail into memory. Disk usage can grow
with the command output.

The model-free sibling of `check`: runs a shell command in the agent cwd
and returns a small result object. It is truthy exactly when `code == 0`, so
existing `if agent.gate(command):` control flow keeps working. Its attributes
are `ok` (bool), `code` (the integer exit code, or `None` on timeout), and
`output` (combined stdout and stderr, limited to its final roughly 4,000
characters). On timeout, `output` includes `timed out after <N>s` and
includes any text output available from the process. Timeout default: the
agent's `timeout`. The instance method also accepts a keyword-only `env`
override; `env=None` inherits the process environment instead of using the
agent's configured overlay. Pure `subprocess` —
never recorded into context, never costs tokens.

## Context state (memory)

`agent.context` is a list of classic **OpenAI-format** messages:
`{"role": "user"|"assistant"|"system", "content": str}`.

- Every command automatically records its **raw** request and answer (never
  the context-prefixed prompt, so transcripts cannot nest/explode).
- Subsequent **dialogue** commands (`ask`, `do`, `write`, `context_*`)
  recall the most recent messages that fit inside `memory_budget`
  characters, prepended as a `## Previous interaction in context` block
  before the `## Current request`.
- **Fact commands run pure**: `check`, `choose`, `items`, `search` and `summarize` never see
  conversation history — a verdict must not be a function of chat
  (paradigm law: context memory colors your dialogues, never your facts).
- `memory=False` (constructor or single call) disables both recording and
  recall. `gate()` and `models()` never touch the transcript.

| Method | Effect | Returns |
|---|---|---|
| `context_summarize()` | Asks the agent for a digest of the recorded history; history left untouched. | `str` (empty if no history) |
| `context_compact()` | Replaces the whole history with one `{"role": "system", "content": digest}` message — future runs recall a bounded summary. | `str` digest |
| `context_clear()` | Wipes the recorded context. | the previous list |

---

## Skills allow-list

`skills` entries resolve by type — **relative paths resolve against the
agent's `cwd`** (the world the harness operates in), and are converted to
absolute paths before the harness sees them, so opencode and codex attach
the same file:

| Entry | Behavior |
|---|---|
| markdown file path | attached with opencode's real `--file` flag; codex inlines the file text into the prompt |
| directory path | every `*.md` inside is attached (sorted); no markdown → `RangerError` |
| plain prose string | injected as a `## Allowed skills / operating grants` bullet — applied after context recall, so it can never be overwritten |

`Ranger(skills=[...])` sets the default; per-call `skills=[...]` replaces it
for that one run; a single entry may be passed bare (`skills="SKILL.md"`).

## Effort

| Effort | Prompt directive | Thinking blocks |
|---|---|---|
| `low` | "be brief, minimal ceremony" | off |
| `medium` | none | as configured |
| `high` | "work carefully, verify before replying" | forced on |

## Stats

`stats=True` switches runs to `--format json` (still returning the plain
string) and records telemetry after each command:

```python
agent.last == {
  "label":   "do",          # which command ran
  "wall_s":  6.83,          # round-trip seconds
  "model_s": 4.27,          # model part time, from opencode timing blocks
  "parts":   1,             # number of text parts
  "chars":   265,           # answer length
}
```

Honesty note: the opencode JSON stream carries timing but **no token/cost
accounting** — ranger reports only what mechanically exists.

## Models discovery

`Ranger.models(match=None, backend="opencode") -> list[str]` (static):
delegates to the backend adapter. opencode runs `opencode models`; codex
cannot enumerate models and raises `RangerError` pointing at
`~/.codex/config.toml` / `model=`. No agent, no tokens, no context recording.

## Multi-agent workflows

`review()` is an ordinary typed call between a builder and critic. Keep any
build-review-fix loop in the caller's Python code; see `examples/multi_agent.py`
for short multi-agent recipes built from `ask()`, `do()`, and `review()`.

```python
task = goal
for _ in range(3):
    report = builder.do(task)
    verdict = critic.review(goal, author=report)
    if verdict.passed:
        break
    task = f"{goal}\n\nAddress the review:\n{verdict.changes}"
```

### `review(subject, author=None) -> Result` (method on the REVIEWER)

Reviews the `subject` in the agent's cwd. `author` may be another Ranger
(a latest recorded answer is injected as claims to verify — never
truth), a bare string, or `None`. Reply contract is frozen and strictly
validated: exactly ONE `VERDICT: APPROVE|REJECT|REQUEST_CHANGES` line,
plus non-empty `FINDINGS:` and `CHANGES:` sections (both may span
multiple lines). Zero, conflicting, invalid, or incomplete replies raise
`RangerError` — review never guesses. Returns
`{"passed": bool, "verdict": str, "findings": str, "changes": str}` —
`passed` is True only on APPROVE. The `Result` is also a dict, so both
`verdict.passed` and `verdict["passed"]` work.

## Backends (harness adapters)

`Ranger(backend="codex")` drives a different headless harness with the
identical public API. All harness-specific translation — CLI flags, output
schemas, sandbox semantics — lives in one adapter class per backend; the
command contracts, context memory and loops are untouched (paradigm law 7:
the harness is a replaceable data plane).

Capability map:

| Setting | opencode | codex |
|---|---|---|
| `model` | `--model` (package default if unset) | `-m`; unset → codex config.toml default |
| `cwd` | subprocess cwd + `PWD` env fix | native `-C` flag |
| `auto` | `--auto` | `--approve-for-me` (workspace-write); `auto=False` → `-s read-only` (exec cannot be interactive) |
| `mode` | `--agent <name>` | not supported — `RangerError` if set |
| `title` | `--title` | not supported — `RangerError` if set |
| `effort` | `"high"` → `--thinking`; prompt directive | `-c model_reasoning_effort="low|high"` |
| skills: files/dirs | native `--file` attachment | inlined into the prompt (codex has no attachment flag) |
| `stats` | wall + model seconds, parts | wall, parts **and real token usage** (`input_tokens`, `cached_input_tokens`, `output_tokens`) |
| `gate()` | harness-free — plain subprocess on every backend | same |

codex runs always capture in JSON (its stream is JSONL; ranger parses
`agent_message` items). opencode captures plain text unless `stats=True`.

### Adding your own harness

```python
import rangers

class MyHarness(rangers._Backend):
    name = "mine"
    install_hint = "install it from https://example.com"

    def build_cmd(self, o, full_prompt, skill_files):
        # o = resolved run options; return (argv, possibly-rewritten prompt)
        return ["mycli", "--run", full_prompt], full_prompt

    def parse_output(self, stdout, want_stats):
        # return (answer_text, telemetry_dict_or_None)
        return stdout.strip(), None

rangers.register_backend("mine", MyHarness)
agent = rangers.Ranger(backend="mine")
```

`build_cmd` decides flags and may inline skills; `parse_output` converts
the harness stream into the answer plus optional telemetry merged into
`agent.last`. Implement `list_models(match)` too if the CLI can enumerate
models. Custom registrations live in-process only.

## Live progress UI

Run `python -m rangers demo --live` in a terminal to watch an offline
two-worker invoice workflow recover from an incorrect draft. The demo uses
scripted workers, synthetic prices and real shell checks.

### Reading a run

`Harness.run`, `Workflow.run` and `Decider.decide` draw a single live panel on
interactive stderr. Jobs appear in execution order with arrows pointing to
their dependencies. The highlighted row shows the active check or worker,
its elapsed time and the most recent failing exit code on a retry.
A tick records a passed gate or a valid decision label. The progress bar
counts completed rows, including final verification. A blocked descendant
uses ⊘. Short terminals follow the active row. Below 40 columns or seven
lines the panel stays hidden.

The footer reports worker calls and available token and cost totals after
each call. A harness cap is a dispatch limit. A workflow with separate
job budgets has no shared cap. Incomplete prices appear as unknown.

### Activity and privacy

On POSIX, the built-in Codex and OpenCode adapters can display tool activity
as they emit JSON lines. Event timing varies by backend. OpenCode needs
statistics enabled, as it is for Agent. The panel omits raw arguments, tool
output, prompts and private reasoning events. Set `RANGERS_DETAILS=1` to
preview Codex commentary and OpenCode text events. These can contain project
data. Keep model, step and job names suitable for display.

Call `rangers.progress(message)` inside an in-process worker callback to
show an explicit public update. Outside the active panel this is a no-op.
Avoid printing over the panel from the same terminal. Use `pretty=False`
on the run or decision to silence it. Redirecting stderr disables the
panel, `NO_COLOR=1` removes colors and `TERM=dumb` disables the panel.
Evaluation batches stay quiet.

### Direct Ranger calls

When `stderr` is a TTY and `pretty=True` (default), each command draws one
morphing opencode-wizard-style line — spinner + elapsed clock while running
(`⠹ search · TODO items in this repo · 00:03`), settling as
`✓ search · 00:07 · <first line of the answer>` or `✗ … · <error>` on
failure. Output is **stderr-only**: returned strings and your stdout stay
byte-clean. Auto-off in pipes/tests; `NO_COLOR` strips colors; `pretty=False`
silences.

## Logging

Ranger logs through the standard-library logger named `ranger`. The library
does not configure handlers; configure logging in the application that uses
Ranger. At `DEBUG`, ranger records command start and finish events; finish
records include the command duration. At `INFO`, loop operations record each
iteration.

## Timeouts & cancellation — what is actually guaranteed

When a run exceeds `timeout`, ranger kills the harness CLI process and
raises `RangerError`. Honesty about the boundary:

- The CLI is spawned in its **own process group**, so its immediate
  children can be identified and torn down by the OS.
- `gate()` commands run in their **own process group**: a timeout returns a
  falsy result with `code=None` and a timeout reason in `output`, while an
  interrupt re-raises; either kills the whole group — no orphaned pipeline
  keeps running.
- The harness CLIs run in their own process group too, but they are not
  always the whole story: opencode executes through a background
  **service**, codex through local subprocesses. A stop cancels the CLI
  client; work already queued inside the harness may still complete on
  its side. ranger cannot cancel what the harness does not expose a
  cancellation handle for.

If you need hard cancellation, run long goals with a small `timeout` in a
sandbox/throwaway directory, or verify outcomes mechanically afterwards
(that is what `check` and `gate` are for).

### Ctrl+C / kernel interrupt

Interrupting (`KeyboardInterrupt`) stops the Python call immediately; the
CLI client process is killed and the live progress UI prints an honest
`✗ … interrupted by user` line and retires its spinner on **every** exit
path (success, error, interrupt) — a cancelled call never leaves a
ticking progress thread behind (the classic wedged-notebook symptom).
The remote-harness caveat above still applies: grandchildren already spawned may outlive the interrupt —
`pkill -f "opencode run"` (or `codex exec`) cleans up strays.

## Errors

All Ranger-specific exceptions derive from `RangerError`:

| Exception | Meaning |
|---|---|
| `RangerError` | A Ranger operation failed. |
| `RangerTimeout` | A harness operation exceeded its timeout. |
| `RangerHarnessError` | The harness CLI was unavailable or failed unexpectedly. |

| Situation | Raised |
|---|---|
| harness CLI not on PATH | `RangerHarnessError("<backend> CLI not found…")` |
| agent `cwd` does not exist | `RangerError` |
| harness process could not be spawned (permissions, ENOEXEC, ...) | `RangerHarnessError` with cause |
| run exits non-zero (bad model, harness error) | `RangerHarnessError` with stderr |
| run exceeds `timeout` | `RangerTimeout("… timed out …")` |
| `write()` target is missing **or not a regular file** after the run | `RangerError` |
| `check()` unparseable, unconfident or contradictory verdict | `RangerError` |
| unknown per-call keyword | `TypeError` |
| unknown `with_config` key | `TypeError` |
| invalid `effort` | `ValueError` (constructor), `TypeError` (per-call) |
| invalid `backend` | `ValueError` |
| skills directory with no markdown | `RangerError` |

## Prompt contracts, for the curious

Each command wraps your input in a frozen prompt the agent must honor:

- `summarize`: read `{absolute path}`, reply summary only.
- `write`: write the file at `{path}`, reply with the path only.
- `do`: accomplish `{goal}` with tools, report what changed.
- `search`: grep for `{goal}`, reply `file:line` report, **no code changes**.
- `check`: decide TRUE/FALSE for `{condition}`, must verify, answer a standalone YES/NO line.

All prompts travel after an option terminator (`--`), so task text can never
be parsed as CLI flags.

These templates are what the unit tests pin — changing a command's prompt
contract is a breaking change, visible in review.

## Offline onboarding

Install this checkout with `python -m pip install .` to use `rangers`.
Use `python -m rangers` to select a specific Python environment.

| Command | What it does |
| --- | --- |
| `rangers doctor --json` | Checks for grep and reports optional backend executables on PATH. Add `--backend codex` or `--backend opencode` to require one. Exit 1 means a required tool is missing. Authentication stays unchecked. |
| `rangers init my-task` | Creates a new directory with editable Python, tests, agent instructions and a version pin. Run `python main.py` and `python -m unittest -v` inside it. |
| `rangers examples --json` | Lists bundled example names. Supply a name to print standalone source. |
| `rangers demo --trace run.json` | Saves a complete scripted run to a new file. Treat traces as private because they can contain model inputs and outputs. |
| `rangers explain run.json --json` | Validates and replays the recorded plan and events without executing commands. For metrics JSONL it summarizes the last record without replay. A successful command means the report was readable. Check `achieved` separately. |
| `rangers learn` | Asks you to predict the result of changing a budget and grades against real offline runs. |

For a noninteractive exercise, read `rangers learn --json`, inspect
`rangers demo --source`, then submit a prediction. Try this deliberately
incorrect prediction to get a hint and exit code 1.

```bash
rangers learn --json --answers '{"accepted":false,"attempts":2,"gates":2}'
```

When adapting the starter, preserve a case where a confident worker fails
verification. Keep that test running offline while changing models or prompts.

## Supervise a running agent

Try `python3 -m rangers.recipes.supervised --output plain` in a background
terminal in Codex. The scripted worker writes a draft invoice. A concurrent
checker spots the unit price, sends a diagnosis, and the next attempt
computes the total. The independent gate checks for 375 cents. This runs
offline in a temporary directory. Inspect the terminal from Codex with
`/ps` where supported. Terminal visibility depends on the parent launching
and retaining the process. A separate Python process cannot attach to
an arbitrary Codex conversation.

`rangers.Runtime` holds registrations. Inside an asyncio loop, call
`runtime.start(agent, goal)` for a background `rangers.Session`, or
`await runtime.run(agent, goal)` to own the run through completion.
For an existing plan use `runtime.start(agent, harness=plan)` and put
the budget on the harness. Use a separate working directory per writer.

```python
from rangers import Budget, Goal, Runtime

async def supervise(agent):
    runtime = Runtime(budget=Budget(max_attempts=3, max_seconds=120), output="plain")

    @runtime.watch(every=2)
    async def check(ctx):
        if (await ctx.gate("grep -qx 125 total")).ok:
            await ctx.tell("The draft contains a unit price. Check quantity.")

    @runtime.on("budget.warning")
    async def warn(ctx):
        await ctx.tell("Finish the current repair and verify the result.")

    session = runtime.start(agent, Goal("Total three items at 125 cents", ["grep -qx 375 total"]))
    result = await session.result()
    return result.achieved, result.cost_usd, result.metrics.cost_source
```

- A checker runs serially during worker calls. Separate checkers run
  concurrently. Hooks run inline at `goal.started`, `goal.finished`,
  `gate.finished` or `budget.warning` (last attempt or last full cost
  reservation). Exceptions abort the session. Use trusted host commands
  for gates. Keep commands fixed and treat feedback as untrusted evidence.
- `await session.tell(message)` reports `delivered` for an acknowledged
  live turn, `queued` for a later call or `duplicate` for repeated input.
  Messages can contain up to 4,000 characters. The queue retains the last
  16. A queued message may never reach a worker if the run ends first.
- `session.pause()` takes effect before the next harness action.
  The deadline keeps running. Use `session.resume()` to continue.
  `await ctx.stop(reason)` interrupts work for verification. A failed
  required gate still fails the run. `await session.cancel()` aborts
  the session. Cancelling a waiter on `session.result()` leaves it running.
  Prefer async callbacks for cancellable work. Python cannot forcibly stop
  a synchronous handler already executing in a thread.
- Read `session.id`, `session.status`, `session.step` and
  `session.events(after=0)`. Each `rangers.Event` has a per-run `seq`.
  Pass the last sequence number as the next cursor. History lives in
  memory. Use `output="jsonl"` for machine-readable events on stderr,
  `plain` for captured terminals, `auto` for the interactive graph, or
  `quiet`. Events omit prompts, tool arguments and results. Choose public
  step and tool names. Treat traces and interactive displays as sensitive.
- Inspect `result.achieved`, `attempts`, `duration`, `tokens`, and
  `metrics.cost_source` together. Set an agent estimate and budget limits
  when prices are unavailable. A missing price cannot establish free usage.
  Live backends may incur costs.

### Let a Codex worker call Python

The default CLI transport queues feedback for the next call. For live
steering and dynamic tools, use a compatible Codex App Server with
experimental dynamic tools enabled by the adapter. Each session owns an
ephemeral thread. Verify support with your installed Codex before relying
on it. This example starts a real model when called.

```python
from rangers import Agent, Budget, Goal, Runtime

async def compute(workspace, model):
    runtime = Runtime(transport="codex-app-server", budget=Budget(max_attempts=2, max_seconds=90))

    @runtime.tool
    def unit_price(sku: str) -> int:
        """Return the catalog price in cents."""
        return {"A": 125}[sku]

    agent = Agent(model, backend="codex", cwd=workspace, auto=True)
    return await runtime.run(agent, Goal("Use unit_price for SKU A and write the price to total",
                                        ["grep -qx 125 total"]))
```

Tools run with the Python host's privileges, outside the model sandbox.
Expose small, explicitly registered capabilities. Validate business rules
inside each function. Use named parameters annotated with `str`, `int`,
`float` or `bool` and small JSON results. Never expose a general command
executor. A model can invoke a registered tool repeatedly.

### Control pipelines from a parent over MCP

From the checkout on Python 3.10+, install `python -m pip install -e '.[mcp]'`.
Configure the parent Codex client in its config.toml with an absolute
executable path from that environment.

```toml
[mcp_servers.rangers]
command = "/absolute/path/to/venv/bin/rangers"
args = ["mcp", "rangers.recipes.supervised:pipelines"]
```

Ask the parent to list `rangers.pipelines`, call `rangers.start` with
`pipeline="invoice"`, then use the returned `run_id` for `rangers.status`,
`rangers.events` (page with `after`), and `rangers.result`. Poll until
terminal and check `achieved`. Use `rangers.tell` with `message`,
`rangers.pause`, `rangers.resume`, or `rangers.stop` for hard cancellation.

Replace the example registry with a trusted installed `module:registry`
dictionary of names to zero-argument functions returning a new session.
Keep stdout exclusively for MCP. Give access only to trusted clients.
Each launch can spend the configured budget. Runs belong to this stdio
process, which cancels workers on disconnect and evicts completed sessions
at 100 entries. Keep durable results separately.
