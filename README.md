# ranger

Ranger is a Python framework for building agents and the harnesses they
work in. Encode a problem-solving method once, run it with different
models, and compare the cost of independently verified outcomes.
**Supervise a worker with rangers 0.17.0.** Run `python3 -m rangers.recipes.supervised --output plain` to watch a checker diagnose a draft and verify the repair offline. [Connect a parent agent, register Python tools and stream progress](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/PROGRAMMABLE.md#supervise-a-running-agent).


**Design with a powerful model. Test whether a lighter one can do the work.**
Run `python3 -m examples.harness_transfer` from this checkout for a fully
offline experiment with scripted workers, synthetic prices and a held-out
task. [Build an agent system and measure its results](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/PROGRAMMABLE.md#agent-systems-goals-and-telemetry).

**Programmable harness preview** · [Methodology](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/METHODOLOGY.md) · [API](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/PROGRAMMABLE.md) · [Offline examples](https://github.com/AlexKay28/rangers/blob/v0.17.0/examples/PROGRAMMABLE.md)

From this checkout, try `python3 -m examples.compare_harnesses`. Use
`import rangers` for command-based steps, final checks, replay, and evaluation.
Existing `import ranger` workflows keep their callable gates and full API.

![CI](https://github.com/AlexKay28/rangers/actions/workflows/ci.yml/badge.svg)
[![PyPI](https://img.shields.io/pypi/v/rangers)](https://pypi.org/project/rangers/)
[![Downloads](https://img.shields.io/pypi/dm/rangers)](https://pypi.org/project/rangers/)

Agent-as-a-library. Run the [opencode](https://opencode.ai) or
[codex](https://github.com/openai/codex) coding agents headlessly from plain
Python code — for agentic-loop prototyping. You write code, not chat.

The whole design follows one paradigm: **the agent is a function call —
Python owns the loop, the harness is just the data plane.** Plan → act →
check → repeat maps 1:1 onto expression, statement and condition. See
[docs/PARADIGM.md](docs/PARADIGM.md) for the seven laws every feature is
reviewed against.

### Choose the next action with Decider

In rangers 0.15.0, a [Decider](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/PROGRAMMABLE.md#decide-which-action-to-take)
can select one of your allowed actions. Python handles dispatch and verification.
Run `python3 -m rangers.recipes.decider` offline to see a scripted decision
model route an invoice discrepancy to a worker and track each cost separately.

### Watch the workflow run

![Live terminal recording of a failed check, worker retry and verified receipt](https://raw.githubusercontent.com/AlexKay28/rangers/v0.17.0/docs/live.gif)

Run `python -m rangers demo --live` in a terminal with rangers 0.16.0 or later.
Follow the active step, retry and final checks in one panel. The example
uses scripted workers and makes no live model calls. For your own code,
run a programmable harness as usual or pass `pretty=False` to silence it.
See [live progress](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/PROGRAMMABLE.md#live-progress-ui) for tool activity,
optional public messages and cost reporting.

### Run a workflow across sessions

Try `python3 -m rangers.recipes.workflow` offline. Two workers calculate an
invoice and produce a receipt. A fresh session reloads the same bundle and
goal, verifies the files and spends zero worker calls.
[Portable agents and dependent jobs](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/PROGRAMMABLE.md#portable-agents-and-persistent-goals)

### Give your coding agent a working example

For `import rangers`, point the agent to [the programmable skill](https://github.com/AlexKay28/rangers/blob/v0.17.0/rangers/SKILL.md).
For existing `import ranger` projects, use [the callable API guide](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/CALLABLE.md).
With rangers 0.14.0 or later, try these commands without credentials.

```bash
python3 -m rangers skill
python3 -m rangers demo
python3 -m rangers demo --source
python3 -m rangers api Harness.run
python3 -m rangers api --json
```

Install or upgrade with `python3 -m pip install --upgrade rangers`.
The installed `rangers` command also works as `python3 -m rangers`.

```bash
rangers doctor
rangers init my-harness
(cd my-harness && python3 main.py && python3 -m unittest -v)
rangers examples --json
rangers examples preflight
rangers examples harness_transfer
rangers demo --trace run.json
rangers explain run.json --json
rangers learn
```

All of these work offline. See [the agent index](https://github.com/AlexKay28/rangers/blob/v0.17.0/llms.txt) and
[CLI guide](https://github.com/AlexKay28/rangers/blob/v0.17.0/docs/PROGRAMMABLE.md#offline-onboarding) for machine-readable options.

To add the programmable skill to a project that uses a `.agents/skills`
directory, run `python3 -m rangers skill --install .agents/skills` from that
project with this build installed. Version 0.17.0 installs `rangers/SKILL.md`
and its `references/` guides together. It preserves local edits. Installation
is optional. For other tools, give the agent this prompt.

> Read the output of `python -m rangers skill`. Start from
> `python -m rangers demo --source`, adapt the checks to my task, and
> exercise success and exhaustion offline before using a live model.

The 0.13.0 PyPI wheel predates these commands. On that version, give the
agent the linked skill and use Python's `inspect.signature` to check the API.

**Documentation map:** [PARADIGM.md](docs/PARADIGM.md) (the seven
design laws) · [ARCHITECTURE.md](docs/ARCHITECTURE.md) (codebase tour +
repository map) · [system-analysis.md](docs/system-analysis.md) (as-is
audit with flow/sequence diagrams) · [API.md](docs/API.md) (full
reference) · [commands.md](docs/commands.md) (command catalog) ·
[ENHANCEMENT-LOOP.md](docs/ENHANCEMENT-LOOP.md) ·
[growth-log.md](docs/growth-log.md) · [live-verification.md](docs/live-verification.md)
· [PUBLISHING.md](docs/PUBLISHING.md)

Capability claims here and in docs/CALLABLE.md are test-pinned: every backticked
`test_*` name cites the suite test that proves the claim, and
tests/test_docs.py fails if a cited test stops existing or a pinned claim
loses its citation.

<p align="center">
  <img src="https://raw.githubusercontent.com/AlexKay28/rangers/main/docs/cheatsheet.png" alt="ranger command cheatsheet" width="760">
</p>

## Install

```bash
pip install rangers
```

The distribution is named **`rangers`** on PyPI; the Python import remains
`import ranger`. For development from a clone: `pip install -e .[dev]`.
Maintainers: see the [publishing checklist](docs/PUBLISHING.md) before any
release.

Requires a harness CLI on PATH — one is enough: [opencode](https://opencode.ai)
(default backend), [codex](https://github.com/openai/codex), `pi`, `claude` or
`openhands` (see the Backends section). On a distro-pegged
pip (e.g. 22.x) an editable install can fail with "build backend is missing
the build_editable hook" — fix the tool, not the package:
`pip install -U pip`, then retry.

## Quick start (no clone needed)

Straight from GitHub, then a one-line sanity check in your terminal:

```bash
pip install git+https://github.com/AlexKay28/rangers

python -c "import ranger; print(ranger.Ranger.models(match='claude'))"
```

The check needs no model or API budget — it just lists what your local
opencode CLI offers. Got model ids back? You're ready:

```python
import ranger
agent = ranger.Ranger(model="<one of the ids above>")
print(agent.ask("say ok"))
```

Runnable applications live in [examples/](examples/): quickstart, model
discovery, a full agentic loop, a self-hosted project-growth loop, plus
day-to-day recipes — repair a red test command, independently review a
local diff before merge, review one file, draft release notes from git
history, compose an async repair loop with other awaited work, fan out
independent bounded loops in one par_map, and leave a durable JSONL audit
trail of what ran. They are organized by use case in the
[examples index](examples/README.md): getting started, code work, monitoring,
agent reasoning, multi-agent, backends, and no-model dummy runs.

Live progress: each command draws a morphing line on stderr while it runs
(`⠹ search · TODO items in this repo · 00:03`) and settles as
`✓ search · 00:07 · <first line of answer>` — opencode-wizard style, colors
included. It auto-disables in pipes/tests and honors `NO_COLOR`;
turn it off with `pretty=False`.

Model priority: explicit `Ranger(model=...)` → `$RANGER_MODEL` env var →
package default; when the package default is what a run actually resolves
to, ranger logs a one-time staleness warning on the `ranger` logger.

## Usage

```python
agent = ranger.Ranger(model="openrouter/anthropic/claude-sonnet-4.5")
agent.summarize("notes.md")          # -> str summary of the file
agent.read("notes.md", "What decision does it make?")  # -> focused file answer
agent.write("a one-page report on X")  # -> path of the file the agent wrote
agent.do("rename all *.txt files in data/ to *.md")  # -> report of CLI-like work
agent.edit("src/parser.py", "Handle empty input")   # -> one bounded file change
agent.search("where do we parse config?")            # -> multiline findings report
agent.trace("parse_config")                 # -> definition, callers, and data flow
agent.test()                              # -> read-only test failure diagnosis
agent.lint()                              # -> read-only lint/format diagnosis
agent.diagnose("ValueError: invalid token")  # -> root cause and minimal fix direction
agent.critique("src/parser.py")           # -> focused read-only code review
agent.ask("anything at all")         # -> raw prompt, raw answer
agent.check("all tests pass")        # -> YES/NO verdict as a bool
agent.extract("failing tests under tests/",
              keys=["file", "test_id", "reason"])   # -> typed rows, or error
agent.gate("python -m pytest -q")    # -> exit-code booleans, no model
agent.until("make the tests green", gate_cmd="python -m pytest -q")
                                    # -> loop: plan/do/verify until green
agent.until("make the tests green", gate_cmd="python -m pytest -q",
           token_budget=20_000)     # -> same loop, bounded by spend too
agent.quote("review src/ for dead code")  # -> the exact prompt priced, free
agent.costs_reset()                  # -> zero the ledger, returns the old one
print(agent.costs)                   # -> {"calls": ...} what the loop cost
```

Spend control is layered: `quote()` previews a run before you pay (zero
model calls), `token_budget=` on `until()`/`resolve()` stops a loop the
moment the ledger crosses the line (red result carries
`budget_exhausted: True` — never a fabricated success), and
`agent.costs` reports what everything actually cost. For durable evidence
of WHAT ran, add an opt-in `run_log="session.jsonl"` policy
(`with_config(run_log=...)`) — one honest JSONL record per completed run
and gate evaluation, prompt digested (never the text). See
`examples/monitoring/cost_control.py` for the full recipe, and
`examples/monitoring/audit_trail.py` for the audit trail.

Each call is one fresh headless `opencode run` in the agent's working directory
(`cwd=`), with permissions auto-approved so it can actually touch the filesystem.
Pass `session="..."` to share context between calls, `model=` to pick any
`provider/model` ID from `opencode models`. Independent calls can overlap —
async twins (`agent.ask_async`, `do_async`, `search_async`, `write_async`,
`edit_async`, `check_async`, and the loop twins `until_async`/`resolve_async`)
and `agent.par_map(calls, max_concurrency=8)` fan out over
bounded-concurrency subprocesses with the identical contracts — result
dicts byte-identical to the sync loops, and par_map's loop vocabulary
(`{"method": "until", "kwargs": {"gate_cmd": ...}}`) fans out whole bounded
loops, one result slot per spec; the sync methods stay the primary API.
See `examples/code-work/async_loop.py` and
`examples/code-work/par_map_loops.py`.

## Safety rails

Mutating calls carry optional rails — pure-Python path predicates, never
prompt instructions:

```python
agent = ranger.Ranger(allow=["src/**", "tests/**"],   # only these may change
                       deny=["**/.env", "**/secrets*"])  # never these; wins
plan = agent.do("refactor the parser", dry_run=True)   # read-only preview
agent.do("refactor the parser")                         # enforced for real
```

`deny` is checked first and always wins; `edit`/`write` targets are checked
before any subprocess spawns; `do()` requires a git-verifiable cwd when rails
are active and audits the `git status` delta against them after the round —
deletions included (deleting a denied path is as much a violation as
creating one). `edit()` verifies its target's bytes actually changed
(SHA-256 content digest), so a touch-only or identical rewrite is refused.
Pair rails with `snapshots=True`/`rollback()` to make violations recoverable.

## Concurrent fleets (cgroup-limited hosts)

Every harness child inherits your FULL environment. If your orchestrator's
config boots an MCP-server + plugin fleet, so does every child — a fleet of
N Rangers costs ~10·N processes inside one bounded memory cgroup. The trap:
runners start dying with `exit -6` (SIGABRT — a Bun/JSC failed-allocation
abort after the memcg limit) or `Failed to start HTTP Client thread: EAGAIN`
(pids/threads limit). ranger classifies exactly those signatures as
capacity pressure (`RangerHarnessError.capacity`) and paces retries with a
fixed escalating backoff (2.0 → 8.0 → 30.0 s;
`test_capacity_retries_sleep_the_escalating_schedule`) — but the real fix is the
lean-child recipe:

```python
LEAN = str(Path("configs/lean-opencode.json").resolve())  # no mcp/plugin entries

runners = [ranger.Ranger(cwd=f"repo-{i}",
                         env={"OPENCODE_CONFIG": LEAN},   # one Bun process each
                         env_deny=["AWS_SECRET_ACCESS_KEY"],  # secrets stay out
                         retries=3)
           for i in range(n)]
```

`OPENCODE_SESSION_ID` (the orchestrator's own session identity) is ALWAYS
stripped from children (`test_session_id_is_stripped_from_the_child_by_default`)
— a child must never bind back to your session. The
wholesale fix is the `lean_env=True` run option (per-call or
`with_config`) — it rebuilds each child's environment from a frozen curated
allowlist (PATH/HOME/locale/TERM/TMPDIR/SHELL/USER/LOGNAME) instead of
`os.environ`, so nothing inherited can boot the per-runner fleet
(`test_lean_strips_invasive_inherited_vars`); explicit
`env=` vars such as `OPENCODE_CONFIG` still ride through, and the flip of
that inherit-everything default is deferred past 0.11.0 (operator decision,
issue #61). Size
by budget, not hope: safe concurrency ≈ memcg limit ÷ measured per-runner RSS
(on the field fleet this was the difference between ~4 and 19+ runners).
Per-child resource rails compose with it: `child_limits={"as_mb": 1024,
"nproc": 64}` (per-call or `with_config`) arms each child with its own
rlimits via a `prlimit` wrapper (`test_policy_prefixes_the_sync_spawn_argv`),
so one runaway dies at ITS limit instead
of eating the fleet's shared budget. And sense the wall instead of
discovering it: `capacity_check={"memory_pct": 90.0}` (per-call or
`with_config`) reads your OWN cgroup v2 usage/limit before ANY spawn and
refuses with `RangerCapacityError` — measured numbers in the message
(`test_near_limit_memory_refuses_before_spawn_with_measured_numbers`) —
rather than launching doomed runners; size the fleet with
`examples/code-work/fleet_sizing.py` (safe concurrency ≈ memcg limit ÷
per-runner RSS).
Details: "Child process environment" in docs/API.md.

## Model discovery & configuration

```python
import ranger

ranger.Ranger.models()                      # -> all model IDs
ranger.Ranger.models(match="claude")           # -> substring filter

smart = ranger.Ranger(model="openrouter/anthropic/claude-sonnet-4.5")
fast  = smart.with_config(model="openrouter/google/gemini-2.5-flash", agent="build")
```

Every command method also accepts per-call overrides:

```python
fast.search("todo items", title="quick scan")
smart.do("refactor auth", timeout=1800)
```

Overridable: `model`, `timeout`, `auto`, `session`, `agent` (opencode agent
name like "build"/"plan"), `title`, `thinking`. Unknown keywords raise
`TypeError` so typos fail loudly.

See [docs/commands.md](docs/commands.md) for the full command catalog —
every method shipped, tiered by job (core commands, async twins & par_map,
snapshots & rollback, multi-agent interactions, the repair tier) —
[docs/API.md](docs/API.md) for the complete, per-setting API reference
(kept mechanically in sync with the code by the test suite), and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for a high-level tour of
the codebase and its three architectural decisions.

## Context state (memory)

The agent remembers. Every command exchange is recorded to
`agent.context` in classic OpenAI message format
(`{"role": "user"|"assistant"|"system", "content": ...}`) and recent
history (within a character budget) is recalled into later runs — so
follow-ups like "now do the same for tests/" just work.

```python
agent.context         # the message list
agent.context_summarize()   # -> digest of what happened so far
agent.context_compact()     # collapse history to one system digest
agent.context_clear()       # wipe; returns what was cleared
agent.ask("...", memory=False)  # one stateless run
ranger.Ranger(memory=False)      # or a fully stateless agent
```

Context memory colors your dialogues, never your facts: `ask`/`do`/`edit`/`write`
recall the recent conversation; `check`/`critique`/`diagnose`/`lint`/`read`/`search`/`summarize`/`test`/`trace` always run
history-independent, so a verdict is about the repo, not the chat
([PARADIGM.md](docs/PARADIGM.md), law 4).

## Backends (harness adapters)

The same API drives different harnesses; the setting is one constructor
argument, per-call overridable:

```python
import ranger

agent = ranger.Ranger(model="openrouter/anthropic/claude-sonnet-4.5")  # opencode (default)
gpt   = ranger.Ranger(backend="codex")            # model from ~/.codex/config.toml
gpt   = ranger.Ranger(backend="codex", model="gpt-5.1-codex")
pi    = ranger.Ranger(backend="pi")              # minimal, token-frugal harness
cl    = ranger.Ranger(backend="claude")         # Claude Code CLI, headless
oh    = ranger.Ranger(backend="openhands")       # autonomous headless runs

ranger.register_backend("mine", MyHarnessAdapter)  # your own — one small class
```

Harness differences (flags, sessions, sandboxes, output schemas) are
absorbed by one adapter class per backend — see the Backends section of
[docs/API.md](docs/API.md) for the full capability map and the recipe for
adding your own harness.

## Multi-agent interactions

Two (or three) agents, and the expected patterns as ready-made methods —
verdicts are grammar, budgets are honest, reviewers run free of their own
chat history:

```python
both    = builder.second_opinion(critic, prompt)    # {mine, theirs, differs}
verdict = critic.review(subject, author=builder)    # APPROVE/REJECT/REQUEST_CHANGES
outcome = builder.refine_with(critic, goal)          # the two-agent until()
duel    = critic.challenge(builder)                  # adversarial claim attack
talk    = ranger.debate(builder, critic, topic, judge=skeptic)
```

See the Multi-agent interactions section of [docs/API.md](docs/API.md)
and [`examples/multiagent/multi_agent.py`](examples/multiagent/multi_agent.py).
For a standing crew, `ranger.Board()` adds opt-in cross-agent visibility:
agents attached to the same board post each completed dialogue report as a
named row that later runs read back as bracketed NOT-verified claims —
by your explicit act alone, with pure fact calls exempt on both sides
(`test_completed_ask_posts_exactly_one_row`, `test_pure_labels_never_post`).

## Skills allow-list

Grant the agent specific skills or operating rules per run — a markdown
file or directory rides along via opencode's `--file` attachment; plain
prose entries are injected as prompt grants.

```python
agent = ranger.Ranger(skills=[
    "skills/haiku/SKILL.md",        # file -> --file attachment
    "skills/pack",                  # dir -> all its *.md attached
    'Always answer in British spelling',  # prose -> prompt grant
])
agent.do("write the changelog", skills=["docs/changelog_style.md"])  # per call
```

## AGI loop, the point of the whole thing

```python
agent = ranger.Ranger(model="openrouter/anthropic/claude-sonnet-4.5")

for i in range(10):
    hits = agent.search(f"TODO and unimplemented spots, pass {i}")
    plan = agent.ask(f"Pick ONE thing to fix from:\n{hits}\nReply with a one-line fix plan.")
    report = agent.do(plan)
    print(f"[pass {i}] {report}")
```
