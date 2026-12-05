---
name: ranger
description: Use the ranger Python library to drive headless coding agents from ordinary Python. Load BEFORE writing a Ranger loop, agent-backed repair or review workflow, multi-agent composition, custom backend, or tests around ranger. Triggers - ranger, rangers, Ranger(), agent-as-a-library, headless coding agent in Python, ask/do/check/until/refine_with, coding-agent loop, агент как библиотека, цикл агента на Python, ранжер. Do NOT use for a hosted agent runtime, background task queue, or streaming chat server - ranger intentionally has none; Python owns the loop.
---

# ranger — agent-as-a-library

`rangers` is the PyPI distribution; the import is `ranger`:

```python
# shell: pip install rangers
import ranger

agent = ranger.Ranger(cwd="/path/to/project", timeout=180)
answer = agent.ask("Find the smallest safe fix for the failing parser test.")
```

Every live Ranger call starts one headless harness CLI process and blocks until
it returns. Python, not an agent runtime, owns the control flow.

## Non-negotiable rules

| Need | Use | Do not substitute |
|---|---|---|
| Open-ended answer or one small plan | `ask(prompt)` | A custom chat loop |
| Make a filesystem change | `do(goal)` | A claim that a change happened |
| Change one existing file only | `edit(file, instruction)` — the target's bytes must actually change (content digest, not mtime): a touch or identical rewrite is an honest `RangerError` | `do()` free rein |
| Deterministic acceptance | `gate(shell_command)` | An agent's opinion |
| Bound or preview a mutation | `allow=[globs]` / `deny=[globs]` / `dry_run=True` (per call or `with_config(dry_run=True)` policy; deny wins; pure-Python path predicates; a round's deletions judge like its creations — deleting a denied path is a violation) | prompt instructions as "safety" (law-4 laundering) |
| Recoverable mutation | `snapshot(tag=...)` before, `rollback(tag)` after — or `until(..., rollback_on_fail=True)` / `fix(..., rollback_on_fail=True)` | `git checkout` hand-rolled; hoping nothing breaks |
| Produce one document | `write(task, path=...)` | Parsing prose for a filename |
| Read-only codebase findings | `search(goal)` / `summarize(file)` / `read(file, question)` / `trace(symbol)` / `test()` / `lint()` / `diagnose(error)` / `critique(file_or_diff)` / `extract(goal, keys=[...])` (typed JSON rows) | `do()` |
| Agent-verified fact | `check(condition)` — add `evidence=True` for `{"ok", "evidence"}` (the verdict's own one-line evidence) instead of the bare bool | Truthy prose; it must parse YES/NO |
| Deterministic acceptance | `gate(shell_command)` | An agent's opinion |
| Bounded repair loop | `until(..., gate_cmd=..., max_iter=N)` | An unbounded `while` loop |
| Spend-bounded loop | `until(..., token_budget=N)` / `resolve(..., token_budget=N)` / `fix(..., token_budget=N)` — charges `agent.costs` (real tokens, else chars/4 estimate) before each round; a budget stop returns `budget_exhausted: True`, never success | Raising `max_iter` and hoping it is cheap enough |
| Independent review | `critic.review(subject, author=claims)` | Trusting the author report |

**Use a mechanical gate whenever one exists.** For a repair, the shell test
command decides success:

```python
result = agent.until(
    "Make the parser tests pass; reproduce first and make the smallest fix.",
    gate_cmd="python -m pytest -q tests/test_parser.py",
    max_iter=2,
)
if not result["achieved"]:
    raise RuntimeError(result["report"])
```

`until` never invents success after its budget runs out. `gate()` returns only
an exit-code boolean and does not call a model.

## Costs, cancellation, and state

- Set an explicit `timeout=` for real work and a small `max_iter`/`rounds`
  budget for every loop. A loop costs one or more full CLI calls per iteration.
- `agent.quote(prompt, label=..., **ov)` prices a run BEFORE you pay:
  zero model calls, composes the exact prompt the matching run would
  send (same seam), and reports `chars_total`, an `est_tokens_in`
  estimate (chars/4 — a preview, not a bill), and a `segments` breakdown
  (`request`/`recall`/`grants`/`effort`/`other`). Use it to decide
  whether history is worth re-sending, and `context_summarize()` /
  `context_clear()` to shed recall weight when the quote says it
  dominates the bill.
- `agent.costs` is the cumulative ledger — `{"calls", "chars_in",
  "chars_out", "tokens_in", "tokens_out", "wall_s"}`, real tokens once
  the backend reports them. Wrap a loop between `costs_reset()` and
  `agent.costs` for bounded per-work-item accounting.
- Need durable evidence of WHAT ran (a multi-day loop leaves costs
  cumulative and `last` one deep)? Set `run_log="session.jsonl"`
  (per-call or `with_config(run_log=...)`) — an append-only JSONL file
  that gains one honest record per completed run and gate evaluation:
  timestamp, label, backend+model, a prompt DIGEST only (char count +
  SHA-256 prefix, never the text), `last_gate` when present, the
  exception class on errors, and the per-run `costs_delta`. Off by
  default: zero behavior change, zero filesystem effects. A missing
  parent directory refuses with `RangerError` — ranger never creates it.
  Turn it on BEFORE the long session starts: records exist only for runs
  made under the option, so a trail configured after the fact is
  honest partial. Line up `with_config(run_log=...)` with
  `costs_reset()` at session start and you have the full picture —
  durable WHAT-ran evidence plus scoped spend — without touching the
  loop code. Bounded loops also log their declared bar: every
  finished `until`/`resolve`/`fix` appends one loop-outcome record
  with the condition text, its digest — computed over the FULL
  text even when an oversized bar is byte-clipped with an honest
  marker — and the verdict together —
  the definition-of-done trail (issue #76;
  `test_achieved_round_two_carries_gate_command_predicate`). The log is
  tamper-evident (issue #75): each row's `prev`
  digest chains it to its predecessor
  (`test_deleted_middle_row_breaks_at_exact_index`), and `ranger.verify_chain
  (path)` reports the first broken link for YOUR audit tools
  (`test_verify_chain_is_exported_caller_tooling`).
- `token_budget=N` on `until()`/`resolve()` bounds a loop by SPEND as
  well: the ledger is charged before every round (metric frozen at loop
  entry — real tokens when the backend reports them, else chars/4). The
  red result carries `budget_exhausted: True` when the budget — not
  `max_iter` — stopped it; a round in flight is never cancelled.
- `skills_budget=N` (per-call or `with_config`) caps each skill file a
  backend INLINES (codex/claude/openhands) at N chars — an unbounded
  grant file is a spend bomb. The excerpt is a verbatim head plus an
  honest end marker; default None keeps whole files.
- Ctrl+C / notebook interrupt raises `KeyboardInterrupt`, stops the CLI client,
  and retires the progress spinner. Long loops put honest partial state in the
  interrupt message; nothing is claimed complete.
- `ask`, `do`, `edit`, and `write` record and recall bounded `agent.context`. Treat it
  as conversational color, never as a fact store.
- `check`, `critique`, `diagnose`, `lint`, `read`, `search`, `summarize`, `test`, `trace`, `review`, challenge judgments, and debate
  judges are memory- and session-free by contract. Do not try to override that
  purity with `session=`.
- A model answer is not a success signal. `check()` rejects ambiguous,
  contradictory, or uncertain replies with `RangerError`.

## Multi-agent work

Interactions are normal Python compositions, not a scheduler or swarm.
Pass another agent's report as **unverified claims** and let the receiver verify
the repository itself:

```python
builder = ranger.Ranger(cwd=".", timeout=180)
critic = ranger.Ranger(cwd=".", timeout=180)

outcome = builder.refine_with(
    critic,
    "Add a regression test for empty parser input and make it pass.",
    max_iter=2,
)
if not outcome["approved"]:
    print(outcome["reviews"][-1]["changes"])
```

Use the smallest fitting pattern:

- `second_opinion(other, prompt)` — compare two answers; disagreement is the
  signal, not a vote.
- `ranger.Board()` — an opt-in cross-agent read-back channel (issue #68):
  `board.attach(agent, name=...)` (a `with_config` clone that shares ONLY
  the board), then every completed `ask`/`do`/`edit`/`write` posts a named
  row (`test_completed_ask_posts_exactly_one_row`) and every later dialogue
  run reads the latest rows back — framed
  "(NOT verified — challenge it with facts if it is wrong)", budgeted by
  `board_budget`, pure fact label runs excluded on BOTH sides
  (`test_pure_labels_never_post`; the NOT-verified frame is pinned
  verbatim — `test_header_is_pinned_verbatim`). Subject to
  law 4: the board is explicit Python state the caller created, never a
  ambient fact store.
- `review(subject, author=...)` — strict `VERDICT`, `FINDINGS`, `CHANGES`.
- `verify_claims(list_of_claims)` — one run, a PASS/FAIL/UNCERTAIN table;
  claims stay unverifiable statements until checked against the repo.
- `challenge(other, claim=..., rounds=1)` — adversarial evidence check.
  `survived` is tri-state: `True` only when attacks ran and every one was
  withdrawn, `False` on any sustained attack or concession, `None` when
  there is no verdict (interrupted, or no attack ever ran — the result
  then says so with `no_attacks: True`). Never read `None` as survival.
- `refine_with(critic, goal, max_iter=2)` — do → review → revise.
- `ranger.debate(a, b, topic, judge=...)` — surface factual disagreements;
  the judge digests evidence and never crowns a winner.

Do not parse model prose yourself. The interaction methods validate their
frozen grammars and raise `RangerError` on malformed or conflicting replies.

## Backends and models

- Use `Ranger(backend="opencode")` (default), `Ranger(backend="codex")`,
  `Ranger(backend="pi")`, `Ranger(backend="claude")`, or
  `Ranger(backend="openhands")`.
  The public API stays the same; CLI flags and output parsing do not.
- Use OpenRouter-style public model IDs in repository files. Do **not** add
  internal provider/model names to code, docs, examples, tests, or commits.
- For a new harness, register a small adapter with
  `ranger.register_backend(name, adapter_cls)`; do not fork command logic.
- Never silently swallow unrecognized harness output: a structured-mode
  run that parses to zero recognized events raises `RangerHarnessError`
  (schema drift), it never masquerades as an empty answer.
- Resolve a model only when needed: explicit per-call model beats constructor,
  then `RANGER_MODEL`, then the effective backend's default.

## Async twins and par_map

Independent calls with no data dependency may overlap — that is caller-side
plain `asyncio`, not a hidden runtime: `asyncio.run(agent.ask_async(...))`
or `agent.par_map(calls, max_concurrency=8)` (one aligned slot per call,
honest per-item exception instances, bounded subprocess concurrency,
frozen prompts byte-identical to the sync commands). The par_map
vocabulary includes the bounded loop twins: `{"method": "until",
"args": [goal], "kwargs": {"gate_cmd": ...}}` fans out whole
`until_async`/`resolve_async` loops, one result dict per spec (`fix`
has no async twin and stays out) — spec-time budget validation means
a bad `max_iter` refuses before a single harness spawns. Cancelling
kills the CLI subtree (POSIX: the whole process group; on Windows only
the direct child), and a cancelled loop twin surfaces as the same
`KeyboardInterrupt`-with-partial-state the sync path raises — nothing
claimed complete, paid-for rounds survive in the message.
Railed `do_async` runs serialize **one at a time per agent** (a
`with_config` clone shares the lock; two Rangers on one repo do NOT
serialize — point them at disjoint `allow` globs), while every
non-railed twin and the ask/gate rounds of loop twins overlap freely.
The sync methods stay the primary API — no streaming, no chat.

## Contributing to this repository

- Read [docs/PARADIGM.md](docs/PARADIGM.md) before changing public behavior.
  The core laws are grammar over vibes, explicit Python state, and a
  replaceable harness data plane.
- Keep normal tests fully mocked. Agent calls use the
  `ranger.subprocess.run` seam; `gate()` uses `ranger.subprocess.Popen`.
  Do not put live opencode/codex calls in the test suite.
- Add truth-table tests for parsers, verdicts, option precedence, and loop
  outcomes. The suite has a strict one-minute budget.
- Update `docs/API.md`, README, examples, and docs gates whenever public API
  changes. Examples must be main-guarded and import-safe.
- Capability claims in README.md/SKILL.md cite their pinning test by name
  (a backticked `test_*`); tests/test_docs.py fails if a cited test stops
  existing or a registered claim loses its citation. An untestable claim is
  either a follow-up issue or a rewrite — not an uncited claim.
- Run `python -m pytest -q`; for releases also run `python -m build` and
  `python -m twine check --strict dist/*`. See [docs/PUBLISHING.md](docs/PUBLISHING.md).

## Tips — hard-won, from real agent-driven projects

These come from ranger resolving its own sprint (issue #1, three runs,
two false-greens caught). Follow them when a ranger loop does real work.

- **The caller owns the verdict.** An agent's `do()` report is narration:
  it can be true, stale, or empty — and string-identical in all three cases.
  Never branch on the report; branch on a mechanical gate.
- **Compound your gates.** `gate_cmd="python -m pytest -q"` is vacuously
  green if no failing test demands the feature. Demand the feature:
  `pytest -q && pytest -q tests/test_X.py -k feature && python -c "assert …"`
  (`pytest -k` exits 5 when nothing matches — the gate stays red until the
  feature's own tests exist).
- **Read `last_gate`, not `report`, on failure.** `until()`'s result carries
  `last_gate: {"kind", "ok", "output"}` — the gate's clipped output is the
  diagnosis; the agent's prose about its own work is not.
- **One task, one context.** `context` recall turns consecutive tasks into
  one blurry dialogue: task N+1's planning answer can be piped straight from
  task N's completed report ("already done"), wasting iterations on
  self-doubt. Isolate: `agent.ask(..., memory=False)`, a fresh `Ranger()`,
  `snapshot(tag=...)` before and `rollback(tag)` after each task, or check
  the cost with `quote()` first. Loop rounds are safe to run memoryless:
  every `until()`/`resolve()` round's `do()` carries the complete goal
  plus the planned step (and the previous gate's diagnostics on
  retries), so `memory=False` strips recall, never the contract.
  Bound the accumulated snapshot refs between
  tasks with `snapshots_prune(keep=5)` — it deletes only helper hidden
  refs, never your working tree.
- **Verify even PASSes.** After a loop claims `achieved`, re-check the
  feature mechanically yourself. Trust, then verify — in that order only
  when the stampede of a deadline demands it; ideally verify, then trust.
- **Fleets on cgroup-limited hosts: run lean children.** N concurrent
  runners × an inherited MCP/plugin fleet = ~10·N processes in one memcg —
  they die with `exit -6` (SIGABRT) or
  `Failed to start HTTP Client thread: EAGAIN` (ranger classifies both as
  capacity pressure and backs off retries 2.0 → 8.0 → 30.0 s
  (`test_capacity_retries_sleep_the_escalating_schedule`), but pacing is
  not capacity). Point each child at a minimal config via
  `env={"OPENCODE_CONFIG": ...}`, or go wholesale with
  `lean_env=True` (per-call / `with_config`) — the curated child env
  that drops every inherited OPENCODE_*/MCP/plugin var by default
  (`test_lean_strips_invasive_inherited_vars`);
  size the fleet ≈ memcg limit ÷ per-runner
  RSS, and cap each child with `child_limits={"as_mb": ..., "nproc": ...}`
  (per-call / `with_config`) so one runaway dies at ITS limit instead
  of tripping the shared memcg (`test_policy_prefixes_the_sync_spawn_argv`).
  Sense the wall instead of discovering
  it: `capacity_check={"memory_pct": 90.0}` (per-call / `with_config`)
  refuses with `RangerCapacityError` before any spawn when your OWN
  cgroup v2 is already past the threshold
  (`test_near_limit_memory_refuses_before_spawn_with_measured_numbers`);
  honest no-op when sensing
  can't read the cgroup; measure per-runner RSS with
  `examples/code-work/fleet_sizing.py`.
  Recipe in docs/API.md "Child process environment",
  "Per-child resource caps" and "Pre-spawn capacity sensing".
- **Budget `retries` for blips, not config.** Auth/token failures are
  transport-class too: `retries` will re-attempt a permanently failing
  model and burn tokens. Fix expired credentials; don't retry them.
- **Make retried edits idempotent — run_log-backed, opt-in.** A timed-out
  edit() usually already wrote the file; the re-spawn re-applies it.
  `with_config(idempotent_effectful=True, run_log="audit.jsonl")` makes
  each retry verify the failed attempt's recorded digests first:
  already landed → honest "[ranger already-applied]" no-op
  (`test_edit_retried_after_post_write_death_noops`), target
  changed externally → loud refusal. No run_log, no protection
  (`test_run_log_off_means_no_protection_and_no_files`; and
  `do()` has no single target — documented-unprotected). Details in
  docs/API.md "Idempotent effectful retries".
- **In your wave loops, branch infra vs. substantive with one check.**
  `ranger.is_infra_failure(exc)` answers "retryable pressure, never
  the content's fault" — capacity crashes, ECONNRESET-class transport
  resets, `RangerTimeout` — while ordinary verdict-ish failures stay
  false (`test_issue72_econnreset_evidence_line_is_infra`; a capacity
  refusal classifies True but is never retried —
  `test_capacity_refusal_is_infra_but_never_retried`). Never spend a goal's reject budget on an infra failure, and
  classify caller-side infra (malformed review JSON, failed verify)
  beside it. The worked pattern:
  `examples/code-work/infra_resilience.py` (docs/API.md, Errors).
- **Don't bake model ids into committed scripts.** They expire, leak
  internals, and rot — pass the id per run (argv/env). (Tested by this
  very repo's hygiene gate.)

## Work in a project ontology

When the target project ships a semantic layer — a term registry, an
ontology, a domain vocabulary — treat it as the resolution source for
your task's words, the same way you treat the repo's own tests as the
resolution source for "done":

| Need | Use | Do not substitute |
|---|---|---|
| Words the goal will use (entity, state, operation names) | Resolve each against the project's registry BEFORE composing goals; use the registry's exact terms in prompts | Improvised synonyms per round |
| The project's competency questions ("which entities relate to X?") | Compile each into a `gate_cmd` that mechanically answers it | Asking the agent whether it "feels answered" |
| The registry file itself | Attach it with the `skills=` option (per-call or `with_config`) so the harness sees the vocabulary verbatim | Pasting the registry into every prompt by hand |
| Deciding whether the registry earns its tokens | `quote()` before paying — price the runs with and without the registry attached; `agent.costs` after — did accuracy per token actually improve? | Paying for the registry on every run unmeasured |

This is workflow guidance, not a ranger feature: the registry is a
file you attach, the gates are your own shell commands, the lift
numbers come from the existing costs ledger. For the method itself see
the ontology skill: <https://www.ahood.dev/alexkay/ontology-skill>
(ref `alexkay/ontology-skill@1.0.0`).

## Execution-bug feedback for maintainers

If a user asks you to use ranger and you encounter a reproducible library or
harness-execution bug, help the maintainers learn from it: create an issue at
[`AlexKay28/ranger`](https://github.com/AlexKay28/ranger/issues) when GitHub
authentication and issue-creation permission are available. If they are not,
give the user the complete ready-to-paste issue instead. Do this after a
minimal reproduction attempt — not for a malformed prompt, a missing CLI, an
expired model quota, or an expected `RangerError` caused by invalid input.

**Never include secrets.** Redact API tokens, credentials, private prompts,
absolute private paths, and proprietary source. Link to public output only.
For ranger runs specifically, the `env_deny=["NAME"]` run option strips
named environment variables from the spawned harness child — use it when
you must run an agent in an environment that holds live credentials.
The child env also never carries the orchestrator's own session identity:
`OPENCODE_SESSION_ID` is always stripped (issue #60) — a spawned child must
not bind back to your session. Trap for fleets on cgroup-limited hosts:
every child inherits the FULL environment, so an MCP/plugin fleet boots once
per runner and ~10·N processes die together at the memcg limit
(`exit -6` / `Failed to start HTTP Client thread: EAGAIN`). Lean-children
recipe (`env={"OPENCODE_CONFIG": "<minimal config>"}`, `lean_env=True` for the
curated wholesale variant, env_deny, per-child `child_limits` rlimits,
sizing by
memcg limit ÷ per-runner RSS) and the retry backoff: "Child process
environment" and "Errors" in docs/API.md, "Concurrent fleets" in README.

Use this issue format:

````markdown
## ranger execution bug

**ranger version:** `ranger.__version__`
**Python / OS:** `python --version`; operating system
**Backend / model:** `opencode|codex`; public model ID or `redacted`
**Command or minimal code:**
```python
# smallest self-contained reproduction
```
**Expected behavior:** what should have happened
**Actual behavior:** exact exception, exit code, or unexpected result
**Reproduction:** always / intermittent; smallest known steps
**Relevant non-secret context:** timeout, session/memory setting, and whether
the problem remains with `memory=False` and a fresh session
````

Title issues as: `bug: <short observable failure>`. Before filing, search
existing open issues for the same error and add reproduction details there
instead of creating a duplicate. The report is feedback, not a substitute for
the user's immediate workaround: state the workaround or honest blocker too.

## Choose an example before inventing a workflow

See [examples/README.md](examples/README.md) for runnable recipes:

- `examples/code-work/fix_failing_tests.py` — bounded repair with a real test
  command as the gate.
- `examples/code-work/async_loop.py` — the `until_async` twin next to other
  awaited work; same honesty contract as the sync loop.
- `examples/code-work/par_map_loops.py` — fan out independent bounded loops
  with the par_map loop vocabulary; one result slot per loop.
- `examples/code-work/recoverable_change.py` — snapshot tag -> rail a `do()` ->
  red gate means rollback restores every touched path.
- `examples/code-work/simple_code_review.py` — one file, one strict verdict.
- `examples/monitoring/cost_control.py` — `quote()` before paying, then
  `agent.costs` for what it actually cost.
- `examples/monitoring/audit_trail.py` — the opt-in `run_log` JSONL audit:
  one honest record per completed run and gate evaluation.
- `examples/monitoring/project_health.py` — read-only health snapshot.
- `examples/multiagent/multi_agent.py` — all collaboration patterns.
- `examples/dummy/mechanical_gates.py` — no model or login required.
