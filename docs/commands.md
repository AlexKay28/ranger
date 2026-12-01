# Ranger command catalog

Every Ranger method is **one headless harness CLI run** (`opencode run`
by default; `codex`, `pi`, `claude` and `openhands` via `backend=`),
wrapped in a prompt
template. Methods only differ in (a) the prompt contract with the agent and
(b) the post-check Python performs on the result (e.g. "file must exist").

Status legend:

- ✅ **shipped** — in `ranger/__init__.py`
- 🔜 **next** — trivial to add, same pattern as shipped ones
- 🌱 **later** — needs more than one prompt template (polling, parsing, safety)

## Discovery & configuration (shipped alongside the commands)

### `Ranger.models(match=None) -> list[str]`
Lists `opencode models` IDs; optional case-insensitive substring filter.
Static method, no agent run needed.

### `Ranger.capabilities() -> dict`
Capability flags of every registered backend —
`{name: {"supports_sessions": bool, "native_file_skills": bool}}` —
static like `models()`, no agent run; `register_backend()` customs appear
immediately. Read it instead of hardcoding backend names.

### `agent.with_config(**overrides) -> Ranger`
Immutable-configured copy of the agent — keep a fast one and a smart one side
by side. Accepts any of `model`, `timeout`, `auto`, `session`, `agent`,
`mode`, `title`, `thinking`, `pretty`, `memory`, `memory_budget`, `skills`,
`effort`, `stats`, `backend`, `retries`, `env`, `allow`, `deny`, `dry_run`,
`skills_budget`, `evidence`, `env_deny`, `run_log`, `lean_env`,
`child_limits`, `capacity_check`, `board`, `board_name`, `board_budget`,
`idempotent_effectful` —
every per-call run option — plus `cwd` (agent identity). Unknown keys raise
`TypeError`; the policy-only set `skills_budget`/`evidence`/`env_deny`/
`run_log`/`lean_env`/`child_limits`/`capacity_check`/`board`/`board_name`/
`board_budget`/`idempotent_effectful` has no constructor keyword, so
`with_config` is its
only policy path
(`run_log=<jsonl path>` turns on the append-only audit trail: one honest
record per completed run and gate — see the Run audit log section of
docs/API.md; `idempotent_effectful=True` turns on the run_log-backed
replay guard for retried write/edit/transform runs — see the
Idempotent effectful retries section of docs/API.md; `board=<ranger.Board>`
+ `board_name=` attach an agent to a
shared board — usually via `board.attach(agent, name=...)`, which is this
exact call — and `board_budget=4000` caps the read-back block; see the
Multi-agent tier of this catalog and the Shared board section of
docs/API.md).

### Per-call overrides
Every command method takes the same run settings as keywords for that single
call: `model=`, `timeout=`, `auto=`, `session=`, `agent=` (opencode agent name,
e.g. `"build"`, `"plan"`), `title=`, `thinking=`. Unknown keywords raise
`TypeError`. Safety rail overrides: `allow=[globs]`, `deny=[globs]` (deny wins;
each list fully replaces the constructor's) and `dry_run=True` (harness
read-only/plan mode; mutating commands skip their mutation post-checks).
Child-env rail: `env_deny=[names]` — environment names stripped from the
spawned harness child after the `env=` overlay (an explicit `env={...}`
cannot bypass it; `env_deny=None` means no USER rail — the default
session-identity strip of issue #60 still always removes
`OPENCODE_SESSION_ID`; keep a policy with `with_config(env_deny=[...])`).
Lean child env: `lean_env=True` (per-call or `with_config(lean_env=True)`)
rebuilds the harness child's environment from a FROZEN curated allowlist
(PATH/HOME/LANG plus the whole `LC_*` family, TERM, TMPDIR, SHELL, USER,
LOGNAME) instead of `os.environ` — an inherited `OPENCODE_*`/MCP/plugin
var can no longer boot its per-runner process fleet; explicit `env=`
vars still merge over the curated base (that is the opt-in channel for
anything extra). See the Child process environment section of
docs/API.md.
Audit trail: `run_log="session.jsonl"` (per-call or
`with_config(run_log=...)`) appends one honest JSONL record per
completed run and gate — prompt digested, never the text.
Per-child resource rails: `child_limits={"as_mb": 1024, "nproc": 64}`
(per-call or `with_config(child_limits=...)`) arms one harness child
with its own rlimits — see the Per-child resource caps section of
docs/API.md.
Pre-spawn capacity sensing: `capacity_check={"memory_pct": 90.0,
"pids_pct": 90.0}` (per-call or `with_config(capacity_check=...)`)
reads the process's OWN cgroup v2 usage/limit before any spawn and
refuses with `RangerCapacityError` when usage is already past the
threshold — see the Pre-spawn capacity sensing section of docs/API.md.
Idempotent effectful retries: `idempotent_effectful=True` (per-call or
`with_config(idempotent_effectful=True)`, bool, default False) with a
`run_log` active makes a retried `edit()`/`write()`/`transform()` run
verify the failed attempt's work against the audit log BEFORE
re-spawning: already landed → honest already-applied no-op, externally
changed mid-retry → loud double-apply refusal — see the Idempotent
effectful retries section of docs/API.md.
Targeted edits are checked before any subprocess spawns; `do()` probes
git-verifiability up front, snapshots the pre-run `git status`, and
audits only the DELTA of that snapshot (paths new to it, or whose XY
status pair changed) against the rails after — pre-existing dirt is
never blamed on the agent. See the Safety rails section of docs/API.md.


### `agent.context_summarize() -> str`
Digest of the recorded session history (an ask-powered summary; history
itself is untouched).

### `agent.context_compact() -> str`
Collapse the whole history into a single `system` digest message — future
runs recall the bounded summary instead of the full transcript.

### `agent.context_clear() -> list[dict]`
Wipe recorded context; returns what was cleared.

### `agent.quote(prompt, label="run", **ov) -> dict`
Price a run BEFORE paying for it — zero model calls, zero side effects.
Composes the exact prompt the matching run would send (the same seam)
and returns `{"backend", "label", "chars_total", "est_tokens_in",
"segments", "skill_files"}`; `segments` splits the bill into `request`,
`recall`, `grants`, `effort` and `other` (inline skill-file bodies and
headers). `est_tokens_in` rounds chars/4 — an estimate, not a bill.
Raise-quoted like the real call: a bad spec fails here, for free.

### `agent.costs -> dict` *(property)*
Cumulative ledger over all completed runs — `{"calls", "chars_in",
"chars_out", "tokens_in", "tokens_out", "wall_s"}`; tokens stay `None`
until a backend reports them. Always recorded, `stats=` not required. In a
`debate`/`refine_with` each agent's ledger is its own.

### `agent.costs_reset() -> dict`
Returns the current ledger and zeroes it — wrap a loop between
`costs_reset()` and `agent.costs` for bounded per-loop accounting:

```python
agent.costs_reset()
result = agent.until("make tests green", gate_cmd="python -m pytest -q")
print(result["iterations"], agent.costs)   # what THIS loop cost
```

All commands auto-record their exchange into `agent.context` (OpenAI message
format); dialogue commands (`ask`, `do`, `edit`, `plan`, `write`, `context_*`) also recall
recent history within a character budget, while fact commands (`check`, `critique`,
`diagnose`, `lint`, `read`, `search`, `summarize`, `test`, `trace`) always run history- and session-independent — context
memory colors your dialogues, never your facts. `memory=False` on the
constructor or any single call disables recording and recall.

### Skills allow-list (shipped)
`Ranger(skills=[...])` or any per-call `skills=[...]` grants the agent
extra skills/tools: markdown files and directories attach via opencode's
`--file` flag (the codex backend inlines them into the prompt); plain-prose
entries are injected into the prompt as
operating grants. `with_config(skills=...)` carries an allow-list on a
configured copy. `skills_budget=N` (per-call or `with_config`) caps each
inlined skill file at N chars — the verbatim head travels, plus a marker
naming where the excerpt ends; prompt spend stays yours to bound.

### Mode / effort / stats (shipped)
- `mode="build"` — run as a named opencode agent (build/plan/general or a
  custom one from the project's opencode config). Per-call override wins;
  legacy `agent=` still accepted.
- `effort="low|medium|high"` — depth directive on every run: low = brevity
  bias, high = forces thinking blocks + verify-before-answering.
- `stats=True` — JSON-mode runs; after each command `agent.last` holds
  `wall_s`, `model_s`, `parts`, `chars`, `session`. JSON mode is also
  the guarded mode: if the run exits 0 with non-empty output that
  matches none of opencode's JSONL event shapes (a harness schema
  drift), the call raises `RangerHarnessError` instead of silently
  answering `""` (see Errors in docs/API.md). Text output with
  `stats=False` is never checked — it is the answer.

## ✅ Shipped — core commands

### `until(goal, max_iter=5, gate_cmd=None, condition=None, rollback_on_fail=False, token_budget=None) -> dict`
The loop primitive. Each iteration: `ask` for ONE next step, `do` it, then a
mechanical verdict — `gate_cmd` (pure exit code) or `condition` (agent YES/NO).
The round's `do()` executes the COMPLETE goal plus the planned step — and on
retries the previous gate's diagnostic output — so even a `memory=False`
agent works against the full contract, never a collapsed one-liner.
Returns `{"achieved", "iterations", "steps", "report"}`; exhausted budget means
`achieved: False`, honestly, never a sympathy iteration. The gate is also
evaluated **before** any work: a green-up-front gate returns
`already_green: True` with zero iterations — a vacuous gate can never
masquerade as an agent achievement. With `rollback_on_fail=True` a git snapshot
is taken before round 1 and a red budget restores the working tree
(`rolled_back: True` + `rollback: {"tag", "restored"}` in the result); without
a git repo nothing is claimed — the keys are simply absent.
`token_budget=N` bounds the loop by spend as well: the cumulative
`agent.costs` ledger is charged per round — real tokens when the backend
reports them, else the chars/4 `quote()` estimate — checked before each
round, so a round in flight is never cancelled. A loop the budget (not
`max_iter`) stops returns `budget_exhausted: True`.

### `ask(prompt) -> str`
Raw prompt, raw answer. The escape hatch every other method is built on.

```python
agent.ask("what design pattern is used in parser.py?")
```

### `summarize(file) -> str`
Read a file, return a concise summary. Great for context-building before a
bigger call.

```python
agent.summarize("notes.md")
```

### `read(file, question) -> str`
Ask a precise, read-only question about one file instead of receiving a general
summary. The path resolves against the agent cwd; the call is history- and
session-independent and its prompt forbids filesystem changes.

```python
agent.read("src/parser.py", "What input shapes can raise ValueError?")
```

### `write(task, path=None) -> str` *(returns file path)*
Freeform document generation. The file **is** the answer; Python verifies it
exists before returning the path. `path=` pins the exact target file.

```python
agent.write("a one-page report on the auth flow", path="docs/auth.md")
```

### `do(goal) -> str`
The CLI-work-horse: mutate the filesystem (create/edit/delete files, run
commands) like a human with a shell, return a report of what changed.

```python
agent.do("rename all *.txt in data/ to *.md")
```

### `edit(file, instruction) -> str`
Make one bounded change to one existing file. The prompt pins its absolute
path and forbids other filesystem changes; ranger also verifies the
target's content (SHA-256 digest before and after the run — issue #48)
actually changed before returning the agent report — a touch-only or
identical rewrite is refused honestly, never mistaken for a change.
Use `do()` for free-roaming work across files.

```python
agent.edit("src/parser.py", "Handle empty input with a clear error")
```

### `plan(goal) -> str`
Think without touching. Produces a numbered implementation plan for a goal —
reading and analysis only, no filesystem changes. Each step references
concrete files and commands, and the reply ends with the single riskiest
assumption. A dialogue command: the exchange is recorded into `agent.context`.

```python
agent.plan("migrate the config loader to TOML")
```

### `search(goal) -> str`
Read-only codebase search. Returns a `file:line` multiline report. Never edits.

```python
agent.search("where do we parse config files?")
```

### `trace(symbol) -> str`
Read-only repository-wide call-path analysis. Reports a symbol's definition,
callers, and relevant data-flow relationships with `file:line` evidence; it
runs without recalled history or a harness session.

```python
agent.trace("parse_config")
```

### `test() -> str`
Run the project's existing test suite and return a concise, read-only failure
diagnosis: relevant evidence, likely root causes, and minimal fix direction.
It never modifies files and runs without recalled history or a harness session.

```python
agent.test()
```

### `lint() -> str`
Run the project's configured lint and format checks and return a concise,
read-only diagnosis: the failing check and error evidence plus minimal
remediation. It never modifies files and runs without recalled history or a
harness session.

```python
agent.lint()
```

### `diagnose(error) -> str`
Diagnose a pasted traceback or error log without rerunning a command. The agent
may inspect relevant local code, then returns an evidence-backed likely root
cause and minimal fix direction. It never modifies files and runs without
recalled history or a harness session.

```python
agent.diagnose("ValueError: invalid token")
```

### `critique(file_or_diff) -> str`
Read-only, focused code review of a file path or diff. It reports concrete bugs,
risks, security issues, and missing tests without editing files; it is history-
and session-independent. Unlike multi-agent `review()`, it returns prose rather
than a structured verdict.

```python
agent.critique("src/parser.py")
```

### `check(condition, **ov) -> bool`
Boolean verdict on repo state. The agent must actually verify (commands, file
reads) and answer with YES/NO as the first word; unparseable answers raise
`RangerError` instead of guessing. The loop-grade primitive for gates.
Opt-in run option `evidence=True` returns `{"ok": bool, "evidence": str}`
instead of the bare bool — the one short evidence line the frozen prompt
allows after the verdict (the inline remainder for early first-word verdicts,
`""` when the reply carried none). The `gate()`/`last_gate` evidence
philosophy extended to conditions. Off by default: `check()` returns exactly
today's bool. Keep a policy with `with_config(evidence=True)`.

### `extract(request, keys, many=True) -> list[dict] | dict`
Structured-data grammar beyond YES/NO (law 2): the agent verifies facts
read-only and must reply with exactly one JSON array of objects (`many=True`,
default) or one JSON object (`many=False`), every object carrying the named
keys. Malformed JSON, trailing prose, non-object rows or missing keys raise
`RangerError` carrying the raw reply — parsed mechanically, never guessed.
Empty array/object is a legitimate "no matches". History- and
session-independent. Deliberate non-goals: no pydantic dependency, no model
registry, no nested schemas — flat `keys` only.

## ✅ Shipped — async twins & par_map (issue #9)

Additive async twins for the call-family commands — same contracts, same
frozen prompts, byte-identical argv (one shared `_prepare_run()` seam; the
sync methods stay the primary API). Cancellation kills the CLI subprocess,
like `KeyboardInterrupt` on the sync path. No chat, no streaming — complete
strings, exactly like today. Concurrency stays yours: plain awaitables and
one helper, no runtime or scheduler object (law 6).

### `ask_async(prompt, **ov) -> str`
Awaitable twin of `ask` — asyncio-spawned CLI process, identical prompt and
result contract.

### `do_async(goal, **ov) -> str`
Awaitable twin of `do` — same "actually do the work" contract, same
report. With rails active, the blocking git helpers (baseline snapshot,
auto-snapshot, post-run delta) run off the event loop via
`asyncio.to_thread` — the identical subprocess calls — and **one railed
do runs at a time per agent** (the whole baseline → run → post-check
section serializes on a per-agent lock); every non-railed twin and the
ask/gate rounds of loop twins still overlap freely. Solo calls are
byte-identical to `do`.

### `search_async(goal, **ov) -> str`
Awaitable twin of `search` — read-only codebase lookup, same output shape.

### `write_async(task, path=None, **ov) -> str` *(returns file path)*
Async twin of `write`; raises `RangerError` if the file was not written,
same mechanical post-check.

### `edit_async(file, instruction, **ov) -> str`
Async twin of `edit`; raises `RangerError` if the single target file was
not modified during the run — same SHA-256 content-digest post-check as
`edit()` (issue #48), not a filesystem-clock heuristic.

### `check_async(condition, **ov) -> bool`
Async twin of `check`; the strict YES/NO verdict grammar is shared with the
sync command — one parser, not two. The `evidence=True` run option and its
shaped return are the twin's too, via the same return-shaping helper.

### `until_async(goal, max_iter=5, gate_cmd=None, condition=None, rollback_on_fail=False, token_budget=None, **ov) -> dict`
Async twin of `until` — the loop primitive as an awaitable: each round
awaits `ask_async` + `do_async`, condition/check-fallback verdicts ride
`check_async`, and `gate_cmd` keeps the **blocking subprocess seam**
exactly as the sync loop runs it (no thread executor; `do_async`'s
rails helpers are the identical git calls, run off the loop — issue
#46). Result dicts are byte-identical to `until`'s, including the
vacuous-green pre-check, `last_gate` evidence, `budget_exhausted` and
the `rollback_on_fail` restore keys. Interrupt honesty: the sync loop
raises `KeyboardInterrupt` with the partial-state note; cancelling the
awaitable (`asyncio.CancelledError`) surfaces as that SAME
`KeyboardInterrupt` with the SAME payload — nothing claimed complete,
paid-for steps survive.

```python
result = asyncio.run(agent.until_async(
    "make tests green", gate_cmd="python -m pytest -q", max_iter=3))
```

### `resolve_async(goal, max_iter=3, gate_cmd=None, condition=None, rollback_on_fail=False, token_budget=None, **ov) -> dict`
Async twin of `resolve` — pre-flight verdict, ONE awaited `plan` (same
frozen template), then bounded awaited do→verdict rounds. Same
`ALREADY_GREEN | PASS | FAILED` tri-state and result dict as `resolve`;
same token_budget/rollback_on_fail contracts; same CancelledError →
KeyboardInterrupt payload mapping as `until_async`.

### `par_map(calls, max_concurrency=8) -> list`
Bounded-concurrency map over independent calls. Each call is a dict with
`method` (`ask` default, `do`, `write`, `edit`, `search`, `check`, or
the loop twins `until` / `resolve`), optional `args`/`kwargs`, and an
optional `agent` (another `Ranger`, defaults to the caller). Returns
one slot per input, aligned in order: the answer on success, or the
exception instance that call raised — nothing is swallowed.
Every spec is validated **before** any harness is spawned; at most
`max_concurrency` CLI subprocesses run at once. Cancelling the `par_map`
awaitable kills all child processes.

The loop vocabulary (issue #20) fans out whole bounded loops onto their
async twins: `{"method": "until", "args": [goal], "kwargs": {"gate_cmd":
..., "max_iter": 3}}` dispatches to `until_async(goal, gate_cmd=...,
max_iter=3)`; `resolve` likewise. The per-item result dict is exactly
what the twin returns called directly — same honesty rules, same
per-round economics — and the twin's own budget guards (`max_iter`,
`token_budget`) also refuse at spec-validation time, before any work
runs. A failing loop leaves the exception instance in its own slot and
never cancels its siblings. `fix` is not in the vocabulary (no async
twin — `attempt` and `refine_with` are out for the same reason).

```python
results = asyncio.run(agent.par_map([
    {"method": "search", "args": ["parseSQL defined"]},
    {"method": "ask",   "args": ["list failing checks"]},
    {"method": "check", "args": ["readme mentions license"]},
], max_concurrency=3))

loops = asyncio.run(agent.par_map([
    {"method": "until",   "args": ["make the parser tests pass"],
     "kwargs": {"gate_cmd": "pytest -q tests/test_parser.py"}},
    {"method": "resolve", "args": ["cover parse() with tests"],
     "kwargs": {"gate_cmd": "pytest -q", "max_iter": 2}},
], max_concurrency=2))      # one full result dict per loop
```

### `gate(command) -> bool`
Fully mechanical sibling of `check` — no model at all: a shell command whose
exit code decides. `agent.gate("python -m pytest -q")`. In `until`, `attempt`
and `resolve`, `gate_cmd` also accepts a **list** of commands — run in order,
short-circuiting on the first red, with a per-part breakdown in `last_gate`
so a failure names the exact sub-check that tripped. With a `run_log`
policy active, each completed gate evaluation appends its own audit
record (command digested like a prompt, never the text).

## ✅ Shipped — snapshots & rollback (issue #7)

Recoverability for mutating commands and loops, via one git mechanism —
no container sandbox. Snapshots go to the hidden ref
`refs/ranger/snapshots/<tag>` through a temporary index: the real index,
staged state and working tree are never touched. All git plumbing rides the
same mocked `ranger.subprocess` seam as the harness runs.

### `snapshot(tag=None) -> dict`
Commit tracked + untracked-but-not-ignored state to the hidden ref;
`tag=None` auto-names `snap-1`, `snap-2`, …; explicit tags must be unique
and shell-safe (`ValueError` otherwise). Also appends to the Python-side
registry `agent.snapshot_log`. Non-git cwd → honest `RangerError`, never a
phantom snapshot. With `Ranger(snapshots=True)`, `do`/`edit`/`write` take a
best-effort snapshot first (skips are logged, not claimed; default off
keeps their subprocess accounting at exactly one harness run).

### `rollback(tag=None) -> dict`
Restore the working tree to a snapshot (tag, or the last one taken).
`git read-tree --reset -u <tree>` rewinds index+worktree; post-snapshot
untracked leftovers are cleaned **by exact path**, never a shotgun. The
listings and the clean run from the repo ROOT, so a rollback from a
subdirectory cwd still covers the whole tree. HEAD, branches and commit
history stay untouched. Returns
`{"tag", "sha", "restored": [...]}` — the paths that actually differed.
Nothing recorded / unknown tag / non-git cwd → `RangerError`.

### `snapshots_prune(keep=5) -> dict`
Maintenance: hidden-ref snapshots accumulate forever otherwise. Lists the
ranger namespace with `git for-each-ref --sort=creatordate` (each ref's
commit records its creation time — the honest order, independent of the
in-process `snapshot_log` and its gaps across restarts) and deletes the
OLDEST refs beyond the newest `keep` with `git update-ref -d`; pruned tags
leave `snapshot_log`. Ref plumbing only — working tree, index, HEAD,
results and foreign refs untouched. `keep` must be a positive int
(`ValueError`; `keep=0` would destroy every safety buffer, minimum 1).
Returns `{"pruned": [...], "kept": [...]}`, tags oldest-first.

### `attempt(goal, gate_cmd=None, condition=None) -> dict`
The single-shot honest sibling of `until`: ONE `do()` of the goal, then a
mechanical verdict — `gate_cmd` (pure exit code), else `condition` (agent
YES/NO), else `check("the goal is fully achieved: {goal}")`. Like `until`,
the gate is evaluated **before** any work: an already-green gate returns
`passed: True, already_green: True` with zero agent runs. Returns
`{"passed", "already_green", "goal", "report", "last_gate"}` — `last_gate`
carries the gate's own evidence, so a red outcome is a diagnosis.

```python
agent.attempt("add __repr__ to Parser",
              gate_cmd="python -m pytest -q tests/test_parser.py")
```

### `resolve(goal, max_iter=3, gate_cmd=None, condition=None, rollback_on_fail=False, token_budget=None) -> dict`
The resolver distilled into one call: pre-flight gate check (already green →
`status: "ALREADY_GREEN"`, zero model runs), then ONE `plan()` (think before
touching), then a bounded loop of plan-guided `do()` rounds with a mechanical
verdict each — no sympathy pass when the budget ends. Returns
`{"status": "ALREADY_GREEN"|"PASS"|"FAILED", "goal", "plan", "iterations",
"report", "last_gate"}`. Gates must assert contracts, not prose.
`rollback_on_fail=True` snapshots before round 1 and restores the tree when
the budget ends red (`rolled_back: True` + `rollback: {"tag", "restored"}`);
absent keys mean no snapshot existed — never a claimed restore.
`token_budget=N` additionally bounds the loop by spend (`agent.costs`:
real tokens when reported, else the chars/4 quote() estimate, checked
before each round); a `FAILED` the budget — not `max_iter` — stopped
carries `budget_exhausted: True`. `max_iter` must be a real int ≥ 0
(bools refused); a zero-round budget returns `FAILED` up front — no
`plan()` call, nothing spent beyond the pre-verdict.

```python
agent.resolve("add coverage for parse()",
              gate_cmd=["python -m pytest -q",
                        "python -m pytest -q -k parse"])
```

### `verify_claims(topic, max_claims=5) -> list[dict]`
Deep-research reasoning command: one `ask()` extracts up to `max_claims`
verifiable claims about the topic (one per line, each prefixed `CLAIM:`),
then EVERY claim is verified mechanically with a fresh, memory-free
`check()`. Returns `[{"claim", "verdict": "PASS"|"FAIL"|"UNCERTAIN",
"ok": True|False|None}]` — a `check()` that raises `RangerError` becomes
`UNCERTAIN`, never a guess. No parseable `CLAIM:` lines raises
`RangerError`.

```python
agent.verify_claims("the retry logic in ranger's _run()")
```

## ✅ Shipped — multi-agent interactions (5)

Verdicts are grammar, budgets are honest, reviewers run free of their own
chat history. Full contracts in [API.md](API.md#multi-agent-interactions).

### `second_opinion(other, prompt) -> dict`
Same prompt, two agents: `{"mine", "theirs", "differs"}`.

### `review(subject, author=None) -> dict` *(method on the REVIEWER)*
APPROVE/REJECT/REQUEST_CHANGES verdict with findings; unparseable answers
raise `RangerError` — review never guesses. The reviewer sees the subject,
not the author's chat history.

### `refine_with(critic, goal, max_iter=3) -> dict`
The two-agent `until`: do → review → fix → repeat, until the critic approves
or the budget runs out.

### `challenge(other, claim=None, rounds=2) -> dict` *(method on the CHALLENGER)*
Adversarial attack on another agent's claim or last answer. `survived`
is honest (law 3): `True` only after at least one landed attack, all
withdrawn; `False` on any SUSTAINED ruling or CONCEDED defense; `None`
when no verdict exists — interrupted, or no attack ever ran (`rounds=0`
returns `{"survived": None, "rounds": [], "no_attacks": True}` — "never
attacked" never masquerades as "survived", the same discipline as
`until()`'s ALREADY_GREEN).

### `debate(agent_a, agent_b, topic, rounds=2, judge=None) -> dict` *(module-level)*
Symmetric exchange, optionally refereed by a third agent.

## ✅ Shipped — multi-agent state: ranger.Board (issue #68)

The opt-in cross-agent read-back channel — a plain Python object the CALLER
creates and attaches agents to. Off by default; no agent sees anything
unless you attached it. Full contract in
[API.md — Shared board](API.md#shared-board).

### `ranger.Board() -> Board`
A visible, in-memory list of rows `{name, ts, label, text}` — the
FULL-TEXT read-back sibling of the `run_log` digest-only audit trail.
Two seams, both inherited from existing contracts:

- **write** — every COMPLETED `ask`/`do`/`edit`/`write` (loop rounds ride
  `ask`+`do`; async twins identical) appends one row named after the
  attached agent. Errored/interrupted runs never post; pure fact labels
  (`check`, `critique`, `diagnose`, `extract`, `lint`, `read`, `search`,
  `summarize`, `test`, `trace`) never post.
- **read** — every dialogue composition prepends the latest rows within
  `board_budget` chars (default 4000), oldest dropped whole, framed as
  NOT-verified claims; `_PURE_LABELS` compositions never see the board.

#### `board.attach(agent, name) -> Ranger`
Sugar for `agent.with_config(board=board, board_name=name)` — the clone
shares the board and NOTHING else (fresh `context`/`_costs`, issue #21).
Duplicate names on one board refuse.

#### `board.rows() -> list[dict]`
Read-only, LATEST-FIRST, fresh dicts.

#### `board.post(text, name="caller", label="note") -> dict`
Caller-side manual note on the same visible record.

#### `board.clear() -> list[dict]`
Explicit wipe; returns what was cleared (latest-first).

Not a runtime (no scheduler/threads/discovery), not a fact store (peer
prose is claims), not durable (plain list; `clear()` wipes), no sockets.
With concurrent posters the block reflects the board at compose time —
read-your-writes is never promised.

```python
board = ranger.Board()
scout = board.attach(ranger.Ranger(cwd="repo"), name="scout")
fixer = board.attach(ranger.Ranger(cwd="repo"), name="fixer")
scout.do("find the parser failure and report it")
fixer.do("reproduce the parser failure scout reported on the board")
board.rows()
```

## ✅ Shipped — the repair tier (issue #4)

Bounded repair built OUT of the existing primitives (law 6) atop the #3
rails: mechanical pre-verdicts, honest budgets, per-file isolation,
no destructive git verbs anywhere.

### `fix(problem, gate_cmd=None, condition=None, max_iter=3, rollback_on_fail=False, token_budget=None) -> dict`
Diagnose once (read-only), repair in bounded `do()` rounds with a
mechanical verdict each — no sympathy pass. `max_iter` must be a real
int ≥ 1 (bools and 0 refused — unlike `until()`/`resolve()`, a repair
loop has nothing honest to do with zero rounds). Returns
`{"status": "ALREADY_GREEN"|"FIXED"|"FAILED", "problem", "diagnosis",
"iterations", "last_gate"}`; a green pre-verdict means zero work, and
the diagnosis travels inside every repair prompt.
`token_budget=N` bounds the repair rounds by spend as well (the
`agent.costs` ledger, checked before every round, exactly like
`until()`/`resolve()`); a `FAILED` the budget — not `max_iter` —
stopped carries `budget_exhausted: True`. `rollback_on_fail=True`
snapshots before round 1 and restores the tree when the budget ends
red (`rolled_back: True` + `rollback: {"tag", "restored"}`). Cancellation
raises `KeyboardInterrupt` whose message carries the diagnosis, the
in-flight round count and the last verdict — the same honest-contract
trio as `until()`/`resolve()`.

### `transform(pattern, instruction, max_files=10) -> list[dict]`
Batch `edit()` over the glob's matches (sorted, first `max_files`):
`{"file", "report"}` on success, `{"file", "error"}` on failure — a
sibling's failure never stops the batch. Rails and `dry_run` apply per
file exactly as in `edit()`. No matches → honest `RangerError`.

### `commit(message=None, allow=None, deny=None) -> str`
Stage and commit the working tree, **repo-wide**; returns the commit
sha. Only ever `git add -A --` + `git commit -m` — never push, reset,
clean, checkout or a force anything. `add -A` carries no pathspec: cwd
only decides where git runs, and changes outside cwd are committed too.
Refuses honestly (`RangerError`) on a non-repo cwd, a clean tree, or a
changeset path hitting the
rails (instance `allow`/`deny` defaults apply; per-call lists replace).
`message=None` uses a marked default ("ranger: agent work (…)").

## 🔜 Next batch (planned, same pattern) (0)

## 🌱 Later (0)

No unshipped commands remain.

## Non-goals

- No streaming/chat style interface — blocks until the run finishes, returns a
  string. That's what makes it composable.
- No remote-agent management: one agent, one machine, real time.

## The point

`until` shipped — the README's manual loop is now one call:

```python
agent.until("parser.py: implement the TODO, all tests green",
            gate_cmd="python -m pytest -q")
```

Shipped surface today includes targeted `critique()` and `trace()` alongside bounded `edit()` and free-roaming `do()`,
plus the multi-agent interactions, the
context/memory trio (`context_summarize`/`context_compact`/`context_clear`)
and the run-time knobs (`mode`, `effort`, `stats`, `skills`). The former
planned tier (`fix`, `transform`, `commit`) all shipped — the repair tier
above.
