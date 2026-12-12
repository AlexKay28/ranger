# ranger API reference

Complete reference for everything `ranger` ships. Every public name on this
page is enforced by `tests/test_docs.py` — if a method or setting is added
to the code but missing here, the suite fails.

Version 0.11.0 · Module: `ranger` · Single class: `ranger.Ranger`

---

## Installation & requirements

```bash
pip install -e .          # or: pip install .
```

Requires a harness CLI on PATH — one is enough: [opencode](https://opencode.ai)
(the default backend), [codex](https://github.com/openai/codex), `pi`, `claude`
or `openhands` (see the Backends section below); opencode
is only needed if you actually use the default backend. On a distro-pegged
pip (e.g. 22.x) an editable install can fail with "build backend is missing
the build_editable hook" — fix the tool, not the package:
`pip install -U pip`, then retry.

## Environment variables

| Variable | Effect |
|---|---|
| `RANGER_MODEL` | Default model when `Ranger(model=...)` is not given. Priority: explicit `model=` argument → `RANGER_MODEL` → package `DEFAULT_MODEL` (`openrouter/anthropic/claude-sonnet-4.5`). When resolution falls through to the baked package default, ranger emits a one-time `ranger` logger warning (once per process) — the id may be stale; pass `model=` or set `RANGER_MODEL` to silence it. |
| `NO_COLOR` | Disables terminal colors in the live progress UI (UI is on stderr only). |

Operational detail: `opencode run` resolves its working directory from the
`PWD` environment variable, not merely from the process cwd — ranger sets
`PWD` on every run when `cwd` is provided, so files reliably land where you
pointed the agent.

## Module attributes

| Name | Kind | Meaning |
|---|---|---|
| `ranger.Ranger` | class | The agent class (below). |
| `ranger.RangerError` | exception | Subclass of `RuntimeError`; the base of ranger's exception taxonomy. |
| `ranger.RangerTimeout` | exception | Subclass of `RangerError`; a run exceeded its `timeout`. |
| `ranger.RangerHarnessError` | exception | Subclass of `RangerError`; the harness CLI is missing, could not be spawned, exited with an unexpected failure, or (opencode stats mode; codex always) produced output whose event schema matched nothing (schema drift). `.capacity` is True when the failure signature is environment pressure (issue #60: SIGABRT `exit -6`, thread/resource-exhaustion stderr); `.transport` is True when stderr names a provider-side connection reset (issue #72: ECONNRESET and its phrasings). One check for both: `ranger.is_infra_failure()` — see [Errors](#errors). |
| `ranger.RangerCapacityError` | exception | Subclass of `RangerError` (NOT of `RangerHarnessError`); the opt-in `capacity_check` policy (issue #63) measured the process's own cgroup v2 past the caller's threshold and refused the run BEFORE any spawn — a distinct pre-spawn failure that never counts as a model failure and is never retried. The message carries the measured numbers (current, max, percentage) plus a sizing suggestion — see [Pre-spawn capacity sensing](#pre-spawn-capacity-sensing) and [Errors](#errors). |
| `ranger.is_infra_failure(exc)` | function | ONE caller-side check: True when the exception is an INFRA failure — retryable pressure, never a verdict about the content (issue #72). True for `RangerHarnessError.capacity` / `.transport`, `RangerTimeout` and `RangerCapacityError` (with the shed-load caveat); false for everything else. See [Errors](#errors). |
| `ranger.verify_chain(run_log)` | function | Caller-tooling tamper check for a `run_log` (issue #75): walks the file's hash chain (`prev` digests) and **reports** `{"ok": bool, "rows": n, "broken_at": idx-or-None}` — the 0-based index of the first row that does not link onto its predecessor, or `None`. Never raises on a broken chain (a report, not a runtime decision — law 4: ranger never calls this itself). Missing/empty file → `{"ok": True, "rows": 0, "broken_at": None}` (absence is not tampering); an existing-but-unreadable file → `{"ok": False, "rows": 0, "broken_at": None}`. See [Run audit log](#run-audit-log). |
| `ranger.DEFAULT_MODEL` | str | Package-default model ID (opencode backend). |
| `ranger.backends()` | function | Sorted names of all registered harness backends. |
| `ranger.register_backend(name, cls)` | function | Register a custom harness adapter — see Backends below. |
| `ranger.Step` | class | Issue #92: one immutable bounded verification step — `(name, instruction, gate, max_iter)` (a frozen dataclass). See [Verification steps](#verification-steps-stepharness). |
| `ranger.Harness` | class | Issue #92: an ordered, validated tuple of steps with one execution contract and a JSON-safe `plan()`; issue #93: `run(agent, trace=[...])` records the decisions as one JSON-safe event stream and `replay(events)` reproduces the outcome offline — no shell, no model — refusing any divergence with a `ValueError` naming the first bad event. See [Verification steps](#verification-steps-stepharness). |
| `ranger.__version__` | str | Package version. |

Design backbone: [PARADIGM.md](PARADIGM.md) — the agent is a function call;
Python owns the loop.

---

## Ranger constructor — all settings

```python
ranger.Ranger(
    model=None,            # str | None — opencode model id "provider/model"
    cwd=None,              # str | Path — agent working directory
    timeout=600.0,         # seconds; RangerError on expiry
    auto=True,             # auto-approve tool permissions
    session=None,          # opencode session id to continue/create
    agent=None,            # legacy alias of mode (kept for compatibility)
    mode=None,             # named opencode agent: "build"/"plan"/"general"/custom
    title=None,            # session title for runs
    thinking=False,        # request thinking blocks
    pretty=True,           # live wizard-style UI on stderr
    memory=True,           # record + recall conversation context
    memory_budget=20000,   # recall cap in characters
    skills=None,           # allow-list: md files/dirs via --file, prose grants
    effort="medium",       # "low" | "medium" | "high" depth directive
    stats=False,           # JSON-mode runs; telemetry in agent.last
    retries=0,             # transport-failure re-attempts per run
    env=None,               # dict merged over inherited os.environ for the child
    allow=None,           # safety rail: path globs the agent MAY touch (None = all)
    deny=None,            # safety rail: path globs the agent may NEVER touch
    snapshots=False,      # opt-in: git snapshot before mutating commands (do/edit/write)
)
```

### Per-run settings, at a glance

| Setting | Default | Meaning |
|---|---|---|
| `model` | `RANGER_MODEL` env → `DEFAULT_MODEL` | opencode model id, "provider/model" (falling through to `DEFAULT_MODEL` logs a one-time `ranger` staleness warning) |
| `cwd` | `None` (process cwd) | agent working directory (also drives the `PWD` fix) |
| `timeout` | `600.0` | seconds before `RangerError` |
| `auto` | `True` | auto-approve tool permissions (headless-friendliness) |
| `session` | `None` | opencode session id to continue/create |
| `agent` | `None` | legacy alias of `mode` |
| `mode` | `None` | named opencode agent ("build", "plan", "general", custom) |
| `title` | `None` | session title for runs |
| `thinking` | `False` | request thinking blocks (forced on by `effort="high"`) |
| `pretty` | `True` | live wizard UI on stderr (auto-off outside TTY) |
| `memory` | `True` | record + recall conversation context |
| `memory_budget` | `20000` | recall cap in characters |
| `skills` | `None` | allow-list: files/dirs via `--file`, prose as grants |
| `skills_budget` | `None` (per-call / `with_config`, no ctor param) | opt-in cap (chars) per skill file INLINED into the prompt (codex/claude/openhands); native file-attachment backends (opencode, pi) send full files through their own channel — unaffected. A clipped excerpt ends with a marker naming the full file path. `agent.with_config(skills_budget=...)` keeps it as a policy |
| `evidence` | `None` (per-call / `with_config`, no ctor param) | opt-in richer `check()` return: with `evidence=True`, `check()` / `check_async()` return `{"ok": bool, "evidence": str}` — the one short evidence line the frozen prompt allows after the YES/NO verdict — instead of the bare bool. Inert for every other command |
| `env_deny` | `None` (per-call / `with_config`, no ctor param) | child-env safety rail: list of environment NAMES removed from the spawned harness CLI's environment, stripped AFTER the `env=` overlay — an explicit `env={"NAME": ...}` cannot smuggle a denied name back in. Names absent from the environment are silent no-ops. Applies to the harness child runs (sync and async twins); `gate()` and ranger's own git plumbing keep today's env. Like `skills_budget`/`evidence` there is no ctor keyword (the ctor sits at its parameter budget), so keep a policy with `with_config(env_deny=[...])` or assign the attribute |
| `run_log` | `None` (per-call / `with_config`, no ctor param) | opt-in run audit trail: path of a JSONL file that grows by ONE honest record per COMPLETED run (sync and async twins — so every `until`/`resolve`/`fix` round) and per completed `gate()` evaluation. Records carry a UTC timestamp, the label, backend + model, a prompt DIGEST only (rendered-prompt char count + a 16-char SHA-256 prefix — never the text), `last_gate` when a gate verdict exists at record time, `status` (`"ok"`/`"error"`/`"retry"` — the replay guard's per-attempt records; the `error` field names the exception class on failure and retry rows) and the per-run `costs_delta` (the `agent.costs` shape, after minus before). Every FINISHED bounded loop also appends exactly one loop-outcome row (`label: "loop"`) carrying the caller's declared predicate beside the final verdict (issue #76 — see [The definition-of-done trail](#run-audit-log)). Every record also carries `prev` — the SHA-256 digest of the previous row's on-disk line (the first row digests a frozen genesis sentinel), forming a tamper-evident hash chain your tools can audit with `ranger.verify_chain()` (issue #75). Append-only with OS-level append semantics (open `"a"`, one write, flush+fsync; rows clamped to the frozen `_MAX_ROW_BYTES` cap so one row is one buffered write) — concurrent agents sharing one file stay line-atomic within the cap, and `verify_chain` reports any residual anomaly. ranger never reads the log back for anything ambient; the one policy-gated exception is the `idempotent_effectful` replay guard (issue #74 — by explicit opt-in it reads its own label/envelope-matching records; no run_log defined means no read-back anywhere). The value is validated at the shared options seam (`ValueError` on non-path/empty/`"None"` values, before any snapshot or agent work); a missing PARENT DIRECTORY refuses at the first append with `RangerError` — ranger never creates the directory. Off by default: zero behavior change, zero filesystem effects. No ctor keyword (parameter budget, like `skills_budget`/`evidence`/`env_deny`); keep a policy with `with_config(run_log=...)` or assign the attribute. See [Run audit log](#run-audit-log) |
| `lean_env` | `False` (per-call / `with_config`, no ctor param) | opt-in LEAN child environment (issue #61): `True` builds the harness child's env from a FROZEN curated allowlist instead of inheriting `os.environ` — the wholesale fix for the inherited-config fleet multiplier (one inherited `OPENCODE_*`/MCP/plugin var boots ~10 processes per child). Composition and rationale in [Child process environment](#child-process-environment). **Current default inherits everything; the flip of this default is deferred past 0.11.0** (operator decision, issue #61). No ctor keyword (the 22-parameter budget, like `skills_budget`/`evidence`/`env_deny`/`run_log`); keep a policy with `with_config(lean_env=True)` or assign the attribute |
| `child_limits` | `None` (per-call / `with_config`, no ctor param) | opt-in per-child resource rails (issue #62): a dict like `{"as_mb": 1024, "nproc": 64}` arms ONE harness child with its own rlimits via a `prlimit --as=... --cpu=... --nproc=... --nofile=...` argv wrapper, so a runaway dies at ITS limit instead of tripping the fleet's shared memcg. Keys (each kernel-honest): `as_mb` (RLIMIT_AS in MiB), `cpu_s` (RLIMIT_CPU in seconds — a spin becomes a loud SIGXCPU), `nproc` (RLIMIT_NPROC — Linux counts PER-USER), `nofile` (RLIMIT_NOFILE). Validated at the shared options seam (`ValueError` on non-dict/unknown key/non-positive-int, before any spawn). See [Per-child resource caps](#per-child-resource-caps). No ctor keyword (the 22-parameter budget, like `skills_budget`/`evidence`/`env_deny`/`run_log`/`lean_env`); keep a policy with `with_config(child_limits=...)` or assign the attribute |
| `capacity_check` | `None` (per-call / `with_config`, no ctor param) | opt-in pre-spawn capacity sensing (issue #63): a dict like `{"memory_pct": 90.0, "pids_pct": 90.0}` makes ranger read the process's OWN cgroup v2 usage/limit (`memory.current`/`memory.max`, `pids.current`/`pids.max` — the entry located via `/proc/self/cgroup`, the v2 mount resolved from `/proc/mounts`, with the standard `/sys/fs/cgroup` as fallback: hybrid hosts mount v2 at `.../unified`) at the shared prep seam — BEFORE any spawn, on BOTH transports — and REFUSE the run with `RangerCapacityError` when usage already exceeds the threshold percentage of max, instead of launching doomed children to learn the ceiling. Values are percentages in (0, 100]; validated at the shared options seam (`ValueError` before any snapshot or spawn). Honest negatives are documented no-ops that PROCEED, never a fabricated verdict and never a failed run: cgroup v1 hosts, hidden/unreadable cgroup or proc files, and `"max"` = no limit (nothing to refuse against). The refusal is a distinct pre-spawn failure — NOT `RangerHarnessError.capacity` — and is never retried. See [Pre-spawn capacity sensing](#pre-spawn-capacity-sensing). No ctor keyword (the parameter budget, like `skills_budget`/`evidence`/`env_deny`/`run_log`/`lean_env`/`child_limits`); keep a policy with `with_config(capacity_check=...)` or assign the attribute |
| `idempotent_effectful` | `False` (per-call / `with_config`, no ctor param) | opt-in idempotent replay guard for effectful commands (issue #74): `True` (bool, validated at the shared options seam) turns run-`retries` respawns of `edit()`/`write()`/`transform()` (per-file edit()s) into mechanically VERIFIED replays — **but only with a `run_log` active**: the audit log IS the store, and without one the guard is honestly inert (no sidecar file, documented plainly — zero protection without a run_log, not a silent one). Armed + with a log, each retried effectful run records `envelope_digest` (frozen prompt + resolved target identity), `before_digest` and `after_digest` (16-hex SHA-256 content prefixes of the target; the record's own absence markers when there is no single readable target), and BEFORE each re-spawn the replay hook decides: work already landed (current target bytes == the failed attempt's recorded after, and it differs from the pre-run baseline) → the re-spawn is skipped and the call completes with an honest `"[ranger already-applied]"` report; target externally changed mid-retry (current differs from the recorded after) → a **loud `RangerError` refusing the double-apply**, never a silent re-edit; no record / unreadable target / `dry_run` → today's behavior, byte-identical. `do()` names no single target, so retried do()s (and loop `do` rounds) are documented-unprotected — their records carry the three digest fields as honest `null` absence markers, and protection is never faked. The #60 backoff schedule is untouched: backoff PACES the retry, this guard makes it SAFE. No ctor keyword (the parameter budget, like `skills_budget`/`evidence`/`env_deny`); keep a policy with `with_config(idempotent_effectful=True)` or assign the attribute. See [Idempotent effectful retries](#idempotent-effectful-retries) |
| `board` | `None` (per-call / `with_config` / `Board.attach`, no ctor param) | opt-in shared board (issue #68): a `ranger.Board` the CALLER created and attached this agent to (usually `board.attach(agent, name=...)`, sugar for `with_config(board=..., board_name=...)`). Turns on BOTH seams: every COMPLETED `ask`/`do`/`edit`/`write` posts one `{name, ts, label, text}` row (loop rounds per completed round; async twins identical; errored/interrupted runs and pure fact labels NEVER post), and every dialogue composition prepends the latest rows as a NOT-verified read-back block. Validated at the shared options seam (`ValueError` on non-Board values, before any snapshot or spawn); off by default means byte-identical composed prompts. No ctor keyword (the parameter budget, like the other policy knobs); keep a policy with `with_config(board=...)` or assign the attribute. See [Shared board](#shared-board) |
| `board_name` | `None` (set by `Board.attach()`; `with_config`) | this agent's name on its board — every row it posts is labeled with it, so readers see who said what. Must be a non-empty str whenever `board` is set (a nameless row is nobody's voice); a `board_name` without a `board` refuses at the seam as a typo |
| `board_budget` | `4000` (per-call / `with_config`, no ctor param) | cap in characters of the board read-back block: latest-first rows within this many chars, oldest rows dropped WHOLE (never a partial row), fixed NOT-verified header on top. Validated at the shared options seam exactly like `skills_budget` (a positive int) |
| `effort` | `"medium"` | "low"/"medium"/"high" depth directive |
| `stats` | `False` | JSON-mode runs + telemetry in `agent.last` |
| `backend` | `"opencode"` | which harness to drive — see Backends below |
| `retries` | `0` | re-attempts a failed run, transport failures only (`RangerTimeout`, `RangerHarnessError`); infra-classified failures (issue #72: capacity crashes `.capacity` from #60, ECONNRESET-class transport resets `.transport`, and `RangerTimeout` — one check, `ranger.is_infra_failure()`) sleep a fixed escalating backoff (2.0 → 8.0 → 30.0 s) before each respawn, every other failure respawns instantly; prompt-contract failures (`RangerError`) never retry |
| `env` | `None` (inherit all except the always-stripped session-identity vars, issue #60) | dict merged over the child's inherited environment — see [Child process environment](#child-process-environment) |
| `snapshots` | `False` | opt in to best-effort git snapshots before mutating commands (`do`/`edit`/`write`), making rounds recoverable via `rollback()` — see [Snapshots & rollback](#snapshots--rollback) |
| `allow` | `None` (no restriction) | safety rail: path globs the agent MAY touch; non-empty restricts — see [Safety rails](#safety-rails) |
| `deny` | `None` (no restriction) | safety rail: path globs the agent may NEVER touch; checked FIRST — deny always wins |

### Child process environment

Every harness child process (the `ask`/`do`/`edit`/`write`/`read`/`search`/`summarize`/`trace`/`test`/`lint`/`diagnose`/`critique`/`check`
CLI runs, and the `gate()` shell command) sees exactly this environment:

1. **The full inherited `os.environ` of your Python process** — nothing is
   filtered (except the session-identity strip below), so every
   variable you have (including secrets such as API tokens) is
   visible to the child.
2. **`PWD=agent.cwd`** — when `cwd` was provided, ranger overlays `PWD` so the
   harness cwd fix works reliably (see the `cwd` row above).
3. **The `env=` overlay, if any** — the per-instance `env` dict (or a per-call
   `env=` override) is merged **on top** of the inherited environment: it
   extends, it never replaces. Existing keys with the same name are
   overwritten by the overlay; everything else passes through untouched.
4. **The DEFAULT session-identity strip (issue #60)** — the harness's
   own session-identity variables (`SESSION_ENV_STRIP`, currently just
   `OPENCODE_SESSION_ID`) are ALWAYS removed, applied AFTER the overlay
   exactly like `env_deny`, so an explicit
   `env={"OPENCODE_SESSION_ID": ...}` cannot smuggle the orchestrator's
   session into the child. **This is a default behavior change** — and
   deliberate: a library user must never leak their orchestrator session
   into a spawned child. A child that inherits the session id would
   recursively ATTACH to the parent's session, and one runner's context
   would silently color another's runs. **There is no opt-out** — an
   escape hatch (`env_allow=[...]` or honoring the overlay) would
   re-open the smuggling hole the strip exists to close; the supported,
   explicit channel for forwarding a session to a child is the
   `session=` run option. Every other inherited variable still passes
   through byte-identically.
5. **The `env_deny=` rail, if any** — a list of environment *names* that is
   REMOVED from the final child environment (it composes with the
   default strip above). Stripping happens **after**
   the overlay, so a denied name cannot be smuggled back in with an
   explicit `env={"NAME": ...}` — a rail an overlay could bypass would not
   be a rail. Denied names absent from the environment are silent no-ops.
6. **The lean policy, if `lean_env=True` (issue #61)** — the whole
   inheritance chain above is REPLACED: `os.environ` is bypassed
   entirely and the child env is built from a FROZEN curated
   allowlist instead — the variables a CLI harness needs to RUN and
   nothing it merely likes: `PATH` (exec the CLI and its tools),
   `HOME` (config/state home; the XDG defaults derive from it), the
   locale family `LANG` **plus every `LC_*` name** (glibc reads any
   `LC_*` — `LC_ALL`, `LC_CTYPE`, even an exotic `LC_FOO` — so the
   family forwards whole, not by exact name), `TERM`, `TMPDIR`,
   `SHELL`, `USER`, `LOGNAME`. Deliberately out: every `OPENCODE_*`,
   MCP/plugin-ish name (stripping the inherited-config fleet
   multiplier IS the point), API tokens, `XDG_*` overrides (a want,
   not a need — pass one via `env=` if your setup relocates caches).
   Composition order is exact: **curated base ← `PWD`=cwd ← `env=`
   overlays ← `env_deny` ← the always-on session-identity strip
   (last-of-all, so the overlay cannot smuggle the orchestrator's
   session)**. `lean_env` composes the same way on the sync and async
   twins; `gate()` and ranger's own git plumbing keep today's
   full-inherit env, exactly like `env_deny`.

   **Failure shape is today's, unchanged.** A lean child that needs a
   variable the curated base dropped fails with the same honest
   `RangerHarnessError` carrying the CLI's own stderr — no silent
   guessing, no variable added behind the caller's back, and NO magic
   fallback to full inheritance. The supported fix is an explicit
   `env={"NEEDED_VAR": ...}` overlay (it merges over the curated
   base), never a wider frozen list. **Current default is
   `lean_env=False` — the child inherits everything; the flip of this
   default is deferred past 0.11.0 (operator decision, issue #61).**

`env=None` (the default) means no overlay: the child inherits everything
as before, modulo the always-on session-identity strip — when no strip
name sits in `os.environ` the env is even passed as `None`
(byte-identical full inheritance, zero copying). Example:

```python
agent = ranger.Ranger(cwd=".", env={"OPENCODE_LOG": "debug"})
```

Note that the `env=` overlay cannot *remove* an inherited variable —
removal is what the `env_deny=` rail is for (`OPENCODE_SESSION_ID` is
already removed by default, issue #60). Secrets in your environment
are passed through to the agent's harness child **by design** (the agent
may need them); `env_deny` is the mechanical off-switch per name:

```python
agent.ask("hi", env_deny=["AWS_SECRET_ACCESS_KEY",
                          "OPENROUTER_API_KEY"])   # this run only
lean = agent.with_config(env_deny=["AWS_SECRET_ACCESS_KEY"])
```

**Concurrent fleets on cgroup-limited hosts (issue #60 recipe).** A
fleet of N concurrent Rangers each inherits your FULL environment —
when your orchestrator's config boots an MCP-server + plugin fleet,
every child boots it too (~10 processes per runner; ~10·N processes
inside ONE bounded memory cgroup). On a memcg-limited host that shows
up as runners dying with `exit -6` (SIGABRT — a Bun/JSC
failed-allocation abort) or `Failed to start HTTP Client thread:
EAGAIN` (pids/threads limit). ranger classifies those crashes as
capacity pressure and paces retries (see [Errors](#errors)); the real
fix is making each child CHEAP — two rails that compose:

```python
# a config with no mcp/plugin entries; one process per runner
LEAN = str(Path("configs/lean-opencode.json").resolve())

runners = [ranger.Ranger(cwd=f"repo-{i}",
                         env={"OPENCODE_CONFIG": LEAN},
                         env_deny=["AWS_SECRET_ACCESS_KEY"],
                         retries=3)
           for i in range(n)]

# wholesale (issue #61): lean_env rebuilds each child's env from the
# frozen curated allowlist, so NOTHING inherited can boot the fleet —
# the explicit OPENCODE_CONFIG overlay is the one config it sees
runners = [ranger.Ranger(cwd=f"repo-{i}")
           .with_config(lean_env=True, env={"OPENCODE_CONFIG": LEAN},
                        env_deny=["AWS_SECRET_ACCESS_KEY"], retries=3)
           for i in range(n)]
```

Compose with `env_deny` for secrets the harness must not see. Size the
fleet by budget, not hope: safe concurrency ≈ memcg limit ÷ measured
per-runner RSS — on the issue-#60 fleet this was the difference
between ~4 and 19+ safe concurrent runners. The README's "Concurrent
fleets (cgroup-limited hosts)" section carries the trap in full.

**Per-child resource caps (issue #62: `child_limits`).** Backoff paces
the fleet after a capacity crash; `child_limits` stops the NEXT one
from happening: a dict of rlimits applied at spawn turns "13/19
runners die mysteriously" into "one child hits ITS limit and fails
loudly" — the fleet survives and the error names the cramped
resource. It pairs with `lean_env` (process COUNT control):

```python
runners = [ranger.Ranger(cwd=f"repo-{i}")
           .with_config(lean_env=True, retries=3,
                        child_limits={"as_mb": 1024, "nproc": 64})
           for i in range(n)]
```

Mechanism, documented honestly: the resolved spawn argv is prefixed
`prlimit --as=... --nproc=... <cmd>` (util-linux `prlimit(1)`; a
missing binary refuses the run with `RangerError` before any spawn —
never at child-run time). A Python-side `preexec_fn` + `resource
.setrlimit` was evaluated and rejected: it is documented thread-
unsafe in a multi-threaded process and cannot honestly serve the
asyncio transport, while the wrapper gives BOTH transports one
shared argv (law 1) resolved at one prep seam (law 5). Kernel
semantics, stated exactly:

- **The limits apply to the direct child** and are inherited by
  every process the CLI execs/spawns from it.
- **`nproc` (RLIMIT_NPROC) is per-user on Linux**: the cap counts
  processes of the child's real uid, so it may refuse the child's
  OWN fork attempts while other-user processes are unaffected —
  and a whole fleet running under ONE uid shares that count.
- **Memory (`as_mb`) deaths reuse the #60 capacity classification**
  (SIGABRT `exit -6` / an `EAGAIN` stderr marker), and under an
  explicit policy SIGKILL (`exit -9`) and SIGXCPU (`exit -24`, the
  CPU-limit kill) classify `RangerHarnessError.capacity` too — a
  capped child's death paces the escalating backoff like the memcg
  crash it replaced, never launders as a model failure. WITHOUT the
  policy, `-9`/`-24` keep today's unclassified shape.
- Off by default: no policy, no prefix, byte-identical spawns.
  Applies to harness child runs (sync and async twins); `gate()` and
  ranger's own git plumbing keep today's behavior.

**Pre-spawn capacity sensing (issue #63: `capacity_check`).** The
issue-#60 fleet learned its ceiling the expensive way: 19 runners
launched into a memcg that could hold ~4, and every child had to die
for the caller to find out. Capacity is machine-decidable BEFORE the
spawn — `capacity_check={"memory_pct": 90.0, "pids_pct": 90.0}`
(per-call or `with_config`) reads the process's OWN cgroup v2
(`/proc/self/cgroup` locates the relative path, resolved under the
v2 mount — `/proc/mounts` names it, so hybrid hosts with v2 at
`.../unified` are found) and compares `memory.current` vs
`memory.max`, `pids.current` vs `pids.max`, against the policy's
threshold percentage. Past the threshold the run is REFUSED before
any spawn with `RangerCapacityError`, whose message carries the
MEASURED numbers (current, max, percentage) and the sizing rule —
safe concurrency ≈ memcg limit ÷ per-runner RSS (the runnable
companion is `examples/code-work/fleet_sizing.py`). Honest sensing
negatives are documented NO-OPS that PROCEED — never a fabricated
verdict, never a failed run: a cgroup v1 host, a missing or hidden
`/proc/self/cgroup`, unreadable resource files, and `"max"` (no
limit configured — there is nothing to refuse against). Refusal
semantics (law 3): the error is deliberately NOT
`RangerHarnessError.capacity` — that classifies POST-RUN crash
signatures and paces retries — and the transport retry loops never
catch it, so a wall the check can already measure is never re-spawned
into. Off by default: zero cgroup reads, byte-identical runs. It
completes the fleet-reliability chain: `lean_env` makes each child
cheap (no inherited config fleet), `child_limits` caps the one
runaway that slips through, and `capacity_check` refuses to launch
into a box that is already measured full.

**Infra classification for scale callers (issue #72:
`is_infra_failure()`).** The chain above stops the fleet's own
walls; a wave-shaped caller still meets TRANSIENT walls from
outside — the model provider resetting its socket (stderr's
`ECONNRESET: The socket connection was closed unexpectedly`), runs
killed by the clock. One check classifies every such failure:
`ranger.is_infra_failure(exc)` — True for capacity crashes, the
`.transport` reset class and `RangerTimeout`, never for prompt-contract
failures (full contract: [Errors](#errors)). Both transports pace
infra-classified retries on the same fixed 2.0 → 8.0 → 30.0 s backoff
as capacity crashes. The caller-side wave pattern — tri-state loop,
caller-owned infra rules (malformed review JSON, failed verify), a
skip budget only SUBSTANTIVE rejects may spend, and the one-line
machine-readable abort marker — is
`examples/code-work/infra_resilience.py`.

### Per-call overrides

Every command method (`ask`, `summarize`, `read`, `write`, `do`, `edit`, `search`, `trace`, `test`, `lint`, `diagnose`, `critique`, `check`,
`until`) accepts any of the run settings above as a keyword, applying it to
that single call only — **except `cwd`**, which is agent identity and is
constructor/`with_config`-only. Unknown keywords raise `TypeError`
immediately — typos fail loudly, never silently — and bad option
values (`effort`, `evidence`, `skills_budget`, `run_log`, `lean_env`,
`child_limits`, `capacity_check`, `idempotent_effectful`, rail specs, `dry_run`) are refused just as early: the mutating
commands and the loops
(`do`/`write`/`edit`/`until`/`attempt`/`resolve`/`fix`) validate keys
AND values before any git probe or auto-snapshot, so a doomed call
never leaves a phantom snapshot ref behind. Priority rules:

- Per-call value beats constructor value.
- What an explicit per-call `None` means depends on the option:
  `model=None` is "no override" (fall through to constructor/env/
  default), while presence-checked options — `allow`, `deny`, `env`,
  `skills`, `allow`-style lists — treat per-call `None` as a VALUE that
  CLEARS the constructor setting for that call. There is no spelling
  of "inherit `allow`/`deny` per-call" today; re-affirm the rails by
  repeating them in the call.
- Model: per-call `model=` → constructor `model=` → `RANGER_MODEL` env →
  package default **resolved per effective backend** (a per-call
  `backend=` switch never inherits the other backend's default; codex
  without an explicit model uses its own `config.toml` default and passes
  no `-m` at all). Falling through to the baked `DEFAULT_MODEL` emits a
  one-time `ranger` logger staleness warning per process.
- `agent.model` is a live view of that precedence, and assigning it
  (`agent.model = "x"`) is the explicit-choice path — it behaves exactly
  like `Ranger(model="x")` and drives every later run (the value is
  resolved, not stored: reading it back shows what the next run would
  actually use).
- Agent selection: per-call `agent=` → per-call `mode=` → constructor
  `mode=` → constructor `agent=`.
- `effort="high"` implies `--thinking` on that run unless nothing stronger
  was requested; `effort` ∈ {low, medium, high} — anything else raises
  (`ValueError` at construction, `TypeError` per-call).
- **Fact commands run pure**: `check`, `critique`, `diagnose`, `lint`, `read`, `search`, `summarize`, `test` and `trace` drop
  `session=` and skip history recall — a verdict is about the repo, not
  the chat.

### `with_config(**overrides) -> Ranger`

Returns a **copy** of the agent with settings overridden (the original is
untouched). Accepts every constructor run-setting plus `cwd` (normalized to
an absolute path; `cwd=None` restores the process-cwd default) and the
per-call run options (`memory_budget`, `skills_budget`, `dry_run`,
`evidence`, `env_deny`, `run_log`, `lean_env`, `child_limits`,
`capacity_check`, `board`, `board_name`, `board_budget`,
`idempotent_effectful`)
— everything in `_RUN_KEYS`. Unknown keys raise
`TypeError`. The copy takes a
**snapshot** of `context` and `last` — the two agents' histories diverge
from the copy point on. Per-agent mutable state is never shared either:
the copy gets its own `costs` ledger, `snapshot_log`, and
`allow`/`deny`/`env`/`skills` containers from birth, so billing or
snapshotting one side never moves the other's numbers.

    smart = ranger.Ranger(model="…sonnet…")
    fast = smart.with_config(model="…flash…", mode="build")

---

## Commands

### `ask(prompt, **ov) -> str`

Raw prompt in, raw answer out. The escape hatch all other commands build on.

### `summarize(file, **ov) -> str`

Reads a file (path may be absolute or relative) and returns a concise
summary. **Relative paths resolve against the agent's `cwd`, never the
Python process's.**

### `read(file, question, **ov) -> str`

Answers a specific question using only one file, rather than producing
`summarize()`'s general digest. `file` may be absolute or relative to the
agent's `cwd`; relative paths resolve against that cwd. The prompt forbids
modifying, creating, deleting, or renaming files. Like every fact command,
`read()` runs without recalled history or a harness session.

### `write(task, path=None, **ov) -> str`

The file **is** the answer: the agent writes a complete document and must
reply with the path only. Returns the file path, which ranger has
**verified to exist** — if the agent failed to write it, `RangerError` is
raised instead of returning a lie. `path=` pins the exact target file;
without it a `ranger_<slug>_<timestamp>_<random>.md` name is generated in
the agent cwd — the slug is sanitized to safe filename characters (a task
like `"describe src/parser.py"` cannot smuggle a subdirectory), the random
suffix prevents collisions between repeated tasks, and the postcondition is
`out.is_file()` (an existing *directory* does not satisfy the contract).
Empty tasks fall back to slug `ranger_out`.

### `do(goal, **ov) -> str`

Free-roaming filesystem work: the agent may create/edit/delete files and
run shell commands in its cwd, then reports what it did, which files
changed, and what failed. This is "run it like from the CLI".

### `edit(file, instruction, **ov) -> str`

Bounded single-file mutation. `file` may be absolute or relative to the
agent's `cwd`; ranger resolves it to an absolute existing path, instructs the
agent to modify **only** that file, and returns the agent report only after its
**bytes changed**: ranger digests the target's content (SHA-256) before the run
and again after, so a touch-only or identical rewrite cannot pass, and a real
change is never missed to filesystem-tick granularity. A missing, removed, or
unchanged target raises `RangerError`.
Use `do()` when the task legitimately needs to create, edit, rename, or delete
multiple files.

### `plan(goal, **ov) -> str`

Reasoning without mutation: the agent produces a numbered implementation
plan for the goal after reading and analyzing the working directory — the
prompt contract forbids any file modification. Every step must reference
concrete files and commands, and the reply ends with the single riskiest
assumption. A dialogue command: the exchange is recorded into
`agent.context` and recalled in later runs.

### `search(goal, **ov) -> str`

Read-only codebase search (grep/glob over the working directory). Returns a
multiline `file:line` report. The prompt forbids code changes. **Local
files only — the prompt contract steers away from web tools; there is no
technical wall.** For web work, use `ask()` with an explicit web-research
prompt.

### `trace(symbol, **ov) -> str`

Read-only repository-wide call-path analysis. The agent inspects the symbol's
definition, callers, and relevant data-flow relationships, citing each finding
with `file:line` evidence. It must not modify, create, delete, or rename files;
like every fact command, `trace()` runs without recalled history or a harness
session.

```python
agent.trace("parse_config")
```

### `test(**ov) -> str`

Runs the project's existing test suite and returns a concise diagnosis. The
agent must not modify, create, delete, or rename files; on failure it reports
relevant evidence, likely root causes, and minimal fix direction. Like other
fact commands, `test()` runs history- and harness-session-independent.

### `lint(**ov) -> str`

Runs the project's existing lint and format checks and returns a concise
diagnosis. The agent must not modify, create, delete, or rename files; on
failure it reports the relevant check and error evidence plus minimal
remediation. Like other fact commands, `lint()` runs history- and
harness-session-independent.

### `diagnose(error, **ov) -> str`

Diagnoses pasted traceback or error-log text without rerunning a command. The
agent may inspect relevant local code to establish the cause, then returns an
evidence-backed likely root cause and minimal fix direction. It must not
modify, create, delete, or rename files; like other fact commands, `diagnose()`
runs without recalled history or a harness session.

### `critique(file_or_diff, **ov) -> str`

Performs a focused, read-only code review of a file path or diff. The target is
passed through as prompt data (ranger does not parse or validate its format).
The agent checks for bugs, risks, security issues, and missing tests, then
returns prose findings with evidence. It must not modify, create, delete, or
rename files; like other fact commands, `critique()` runs without recalled
history or a harness session. For a strict APPROVE/REJECT interaction between
agents, use `review()` instead.

### `check(condition, **ov) -> bool`

Boolean verdict on repo state. The agent must actually verify (commands,
file reads) and answer with a **line consisting only of YES or NO** (an
early first-word YES/NO also parses, modulo punctuation). ranger returns
`True`/`False` and **never guesses**: an unparseable reply, a reply whose
first line confesses inability ("cannot verify", "unknown"...), or
**contradictory YES and NO verdict lines** all raise `RangerError`. History
and harness sessions are dropped for the call — it is a pure query.

**Opt-in `evidence=True`** (a run option; keep a policy with
`with_config(evidence=True)`) returns a richer dict instead of the bare
bool — the verdict's own one-line evidence, the `last_gate` philosophy
applied to conditions:

```python
result = agent.check("the server binds 8080", evidence=True)
# {"ok": True, "evidence": "config.yaml binds port 8080"}
```

- `"ok"`: the same mechanical True/False the bare form returns.
- `"evidence"`: the one short line the frozen prompt allows after the
  verdict — the next non-empty line after a standalone YES/NO, or the
  remainder of the first line after an inline verdict word (leading
  punctuation stripped); `""` when the reply honestly carried none.
- All `RangerError` paths (unparseable / unconfident / contradictory) are
  byte-identical with or without `evidence=` — the option only enriches
  the success path, it never invents a verdict or softens an error.
- `evidence=` must be a bool (or `None` for off); anything else raises
  `ValueError` at the options seam, before any harness spawn.
- Off by default: without the option `check()` returns exactly today's
  bare bool.

### `gate(command, timeout=None) -> bool`

The model-free sibling of `check`: runs a shell command in the agent cwd
and returns `exit_code == 0`. Timeout (default: the agent's `timeout`)
returns `False`. Pure `subprocess` — never recorded into context, never
costs tokens. With a `run_log` policy active, each completed gate
evaluation appends its own audit record (the command digested like a
prompt — never the text; see [Run audit log](#run-audit-log)).

### `until(goal, max_iter=5, gate_cmd=None, condition=None, rollback_on_fail=False, token_budget=None, **ov) -> dict`

The loop primitive. Each iteration: `ask` for ONE concrete next step toward
the goal → `do` executes it → mechanical verdict. The verdict is `gate_cmd`
(pure exit-code gate) if given, else `condition` (agent-verified YES/NO),
else `check("the goal is fully achieved: {goal}")`. The `do()` call receives
the complete goal plus the planned step — and, on retries, the previous
gate's diagnostic output — so a `memory=False` (context-free) execution
still sees the full contract, never a collapsed one-liner (issue #41).

**Vacuous-green pre-check.** The gate is evaluated *before* any agent work.
A gate that is green before iteration 1 returns immediately:

```python
{
  "achieved": True,
  "iterations": 0,
  "steps": [],
  "report": "",
  "already_green": True,   # the goal was already satisfied — no agent
}                         # work happened and none is claimed
```

This is the honesty rule born of a real false-green: a `gate_cmd` that
passes vacuously (e.g. `pytest -q` when no failing test demands the
feature) must not masquerade as an agent achievement. The pre-check costs
one gate evaluation and is refunded whenever it saves a wasted iteration.
Compound your gates when precision matters — e.g.
`python -m pytest -q && python -m pytest -q tests/test_x.py -k feature`
goes red until the feature's own tests exist.

Normal returns:

```python
{
  "achieved": bool,       # False if max_iter was exhausted — honestly
  "iterations": int,      # 1..max_iter
  "steps": [str, ...],    # the next-step lines the agent chose
  "report": str,          # the agent's last do() report
  "last_gate": {          # the mechanical verdict's own evidence
    "kind": "gate_cmd" | "condition" | "check",
    "ok": bool,
    "output": str,        # gate_cmd output tail (clipped); "" for agent verdicts
  },
}
```

A red `last_gate.output` turns a failure into a diagnosis you can print
or log without re-running the command yourself.

There is no sympathy iteration: an agent claiming "almost done" cannot buy a
fifth round — only the gate can.

**Spend budget (`token_budget=N`).** In addition to `max_iter`, the loop
can be bounded by spend. The cumulative `agent.costs` ledger is charged
before every round: real `tokens_in` when the backend reports them, else
`chars_in / 4` (the same estimate `quote()` previews). The metric is fixed
at loop entry, a round in flight is never cancelled, and a loop the budget
— not `max_iter` — stopped returns an extra key: `"budget_exhausted": True`.
Wrap a loop between `costs_reset()` and `agent.costs` for exact scoped
accounting.

```python
agent.costs_reset()
res = agent.until("make tests green", gate_cmd="python -m pytest -q",
                  max_iter=10, token_budget=20_000)
if res.get("budget_exhausted"):
    print("stopped by spend, not by max_iter; spent:", agent.costs)
```

### `attempt(goal, gate_cmd=None, condition=None, **ov) -> dict`

The single-shot honest sibling of `until()`: ONE `do(goal)`, then a mechanical
verdict — `gate_cmd` (pure exit-code gate) if given, else `condition`
(agent-verified YES/NO), else `check("the goal is fully achieved: {goal}")`.
No loop, no retries, no sympathy.

**Vacuous-green pre-check.** Identical to `until()`: the gate is evaluated
*before* any agent work. A gate that is already green returns immediately and
runs NO agent work:

```python
{
  "passed": True,
  "already_green": True,   # the goal was already satisfied — no agent work
  "goal": goal,            # happened and none is claimed
  "report": "",
  "last_gate": {"kind": "gate_cmd", "ok": True, "output": "..."},
}
```

Normal returns:

```python
{
  "passed": bool,          # the mechanical verdict — never the agent's opinion
  "already_green": False,
  "goal": str,
  "report": str,           # the agent's do() report (narration, not a verdict)
  "last_gate": {           # the mechanical verdict's own evidence
    "kind": "gate_cmd" | "condition" | "check",
    "ok": bool,
    "output": str,         # gate_cmd output tail (clipped); "" for agent verdicts
  },
}
```

Use it when a goal deserves one focused attempt rather than a bounded loop —
the caller keeps the mechanical verdict and its evidence either way.

```python
result = agent.attempt("add a regression test for empty input",
                       gate_cmd="python -m pytest -q tests/test_parser.py -k empty")
if not result["passed"]:
    print(result["last_gate"]["output"])   # the diagnosis, not the prose
```

**Gate sequences (in `until`, `attempt`, `resolve`).** `gate_cmd` also
accepts a list of commands. Parts run in order and short-circuit on the
first red — `a && b && ...` semantics — and `last_gate` gains a `parts`
breakdown naming the exact sub-check that failed (the false-red lesson:
never diagnose a compound gate from one blended blob). A plain string
gate keeps the exact three-key `last_gate`, so nothing downstream breaks.

```python
res = agent.attempt("ship the fix", gate_cmd=["python -m pytest -q",
                                             "test -f CHANGELOG.md"])
res["last_gate"]["parts"]   # [{"cmd", "ok", "output"}, ...] — only for lists
```

### `resolve(goal, max_iter=3, gate_cmd=None, condition=None, rollback_on_fail=False, token_budget=None, **ov) -> dict`

The resolver distilled into one command — the protocol the hand-rolled
resolver scripts follow, with every honesty rule intact:

1. **Pre-flight** — the gate is evaluated *before* any work. Already
   green → `status: "ALREADY_GREEN"`, **zero** model runs.
2. **Plan once** — `plan(goal)`: think without touching, before any file
   changes.
3. **Bounded loop (max_iter)** — each round is one plan-guided `do()`
   followed by a mechanical verdict. The plan travels with every
   iteration; the loop ends at the budget, never at the agent's word.

```python
{
  "status": "ALREADY_GREEN" | "PASS" | "FAILED",   # tri-state, no guessing
  "goal": str,
  "plan": str,            # the plan() output the rounds followed
  "iterations": int,     # rounds actually run
  "report": str,          # the last do() report (narration, not a verdict)
  "last_gate": {...},     # same evidence contract as until()/attempt()
}
```

```python
res = agent.resolve("add coverage for parse()",
                    gate_cmd=["python -m pytest -q",
                              "python -m pytest -q -k parse"])
if res["status"] == "FAILED":
    print(res["last_gate"]["output"])   # which sub-check stayed red, and why
    if res.get("budget_exhausted"):
        print("stopped by token_budget, not by max_iter")
```

### `verify_claims(topic, max_claims=5, **ov) -> list[dict]`

Deep-research reasoning command. Two phases, total honesty:

1. **Extraction** — ONE `ask()` pulls up to `max_claims` factual claims
   about `topic` in the working directory. The prompt contract demands
   one claim per line, each prefixed `CLAIM:`, each verifiable by reading
   code or running commands — no opinions or commentary. If no `CLAIM:`
   lines come back, `RangerError` is raised.
2. **Verification** — every parsed claim is verified mechanically with a
   fresh `check()` call. `check` is history- and session-free by
   contract, so each verdict is an independent fact, not colored by the
   extraction dialogue.

Returns one dict per claim:

```python
[
  {"claim": "retries use exponential backoff of base 2",
   "verdict": "PASS" | "FAIL" | "UNCERTAIN",
   "ok": True | False | None},
]
```

A `check()` that raises `RangerError` (unparseable or contradictory
answer) becomes `"UNCERTAIN"` with `ok=None` — verify_claims() never
guesses.

```python
results = agent.verify_claims("the retry logic in ranger's _run()")
for r in results:
    print(r["verdict"], r["claim"])
```

---

## Context state (memory)

`agent.context` is a list of classic **OpenAI-format** messages:
`{"role": "user"|"assistant"|"system", "content": str}`.

- Every command automatically records its **raw** request and answer (never
  the context-prefixed prompt, so transcripts cannot nest/explode).
- Subsequent **dialogue** commands (`ask`, `do`, `edit`, `write`, `context_*`)
  recall the most recent messages that fit inside `memory_budget`
  characters, prepended as a `## Previous interaction` block before the
  `## Current request`.
- **Fact commands run pure**: `check`, `critique`, `diagnose`, `lint`, `read`, `search`, `summarize`, `test` and `trace` never see
  conversation history — a verdict must not be a function of chat
  (paradigm law: context memory colors your dialogues, never your facts).
- `memory=False` (constructor or single call) disables both recording and
  recall. `gate()` and `models()` never touch the transcript.

| Method | Effect | Returns |
|---|---|---|
| `context_summarize()` | Asks the agent for a digest of the recorded history; history left untouched. | `str` (empty if no history) |
| `context_compact()` | Replaces the whole history with one `{"role": "system", "content": digest}` message — future runs recall a bounded summary. | `str` digest |
| `context_clear()` | Wipes the recorded context. | the previous list |
| `quote(prompt, label="run", **ov)` | Prices a run before paying: composes the exact prompt the matching run would send (same seam, zero spawns, no state change) and measures it. `segments` splits the bill into `request`/`board`/`recall`/`grants`/`effort`/`other`; `est_tokens_in` rounds chars/4 (an estimate, not a bill). A bad spec raises here, for free. | dict, see [commands.md](commands.md) |

## Run audit log

`agent.costs` is cumulative and `agent.last` is one deep — after a
multi-day loop session there was no durable evidence of WHAT ran.
`run_log=<path>` (optional JSONL file; per call, `with_config` policy,
or the instance attribute) fixes that: every **completed** run appends
exactly one record — agent runs on BOTH transports (sync and async
twins, so every `until`/`resolve`/`fix` round records itself) plus
every completed `gate()` evaluation. Interrupted runs never complete,
so they record nothing (same honesty as the costs ledger).

```json
{"ts": "2026-11-30T09:12:03.140617+00:00", "label": "do",
 "backend": "opencode", "model": "openrouter/anthropic/claude-sonnet-4.5",
 "prompt_chars": 4021, "prompt_sha": "6f1d0c9ee3ab45d77",
 "status": "ok",
 "costs_delta": {"calls": 1, "chars_in": 4021, "chars_out": 511,
                 "tokens_in": null, "tokens_out": null, "wall_s": 12.34},
 "prev": "<64-hex chain digest of the previous row>",
 "last_gate": {"ok": false, "output": "2 failed"}}
```

- `prompt_chars` is the **rendered** prompt (recall block, grants,
  skill bodies and directives included) and `prompt_sha` its 16-char
  SHA-256 prefix — a digest ONLY, never the text. The log must never
  leak prompt contents (prompts embed code, file bodies, caller
  prose); for `gate` records the digested text is the command line,
  for the same reason. Set `memory=False` and no skills to make the
  digest track your exact prompt.
- `status` is `"ok"` for a completed run, `"error"` for one that
  refused/errored (timeout, harness failure, contract refusal) — the
  `error` field then names the exception class (e.g.
  `"RangerTimeout"`); `costs_delta` honestly reports zeros on such
  runs. A red gate is a *completed* evaluation: `"status": "ok"` with
  `"ok": false`.
- `last_gate` appears when a gate verdict exists at record time
  (`self._gate_last` — loops set it before every agent run of the
  next round); `gate` records carry `ok` instead.
- `costs_delta` is `agent.costs`-shaped, after minus before, per run.
- **Effectful labels carry the replay-guard evidence** (issue #74):
  records for `do`/`edit`/`write` additionally carry `envelope_digest`
  (16-hex prefix of the frozen prompt + resolved target identity),
  `before_digest` and `after_digest` (content prefixes of the single
  target, `after` digested at the same post-run moment the record
  stamps label/backend/model). `null` is the honest absence marker —
  no single readable target: every `do()` (free-form work names no
  one file), or a target that is missing/unreadable at digest time.
  Records for every other label keep the exact key set above. With
  `idempotent_effectful` on, a retried effectful run also appends one
  `"status": "retry"` attempt record per failed attempt, and a skipped
  re-spawn completes as `"status": "ok"` marked `"already_applied":
  true`.
- **Loop outcome records carry the declared definition-of-done**
  (issue #76): every FINISHED bounded loop (`until`, `resolve`,
  `fix`, and their async twins — achieved in a round,
  exhausted-red, vacuous-green pre-check or zero-round budget)
  appends exactly one record `"label": "loop"`, `"kind": "until" |
  "resolve" | "fix"`. Beside the final verdict it carries `ok`, the
  rounds `iterations`, **`predicate` — the caller's declared bar,
  text** — and **`predicate_digest`** (the same 16-hex
  SHA-256 prefix family as `prompt_sha`, computed over the FULL
  declared text). An over-budget predicate (unbounded caller text)
  is clipped at the frozen byte budget: the row gains
  `predicate_clipped: true`, the text ends with the frozen
  `…[clipped]` mark, and `predicate_digest` stays over the full
  text — a clipped bar is never presented whole, and the caller's
  audit-compare is exact.
  `backend`/`model` stay
  `null` (no subprocess, no model — like `gate` records) and there
  is deliberately no `costs_delta`: the loop spans runs that each
  recorded their own delta, and a zero here would be a fabricated
  measurement. `budget_exhausted: true` appears only when the spend
  budget (not `max_iter`) stopped the loop. The predicate is the
  text that already gated the loop mechanically: the `gate_cmd`
  (a sequence recorded as its documented `part1 && part2`
  short-circuit semantics), the `condition` claim, or the frozen
  goal-fallback sentence `"the goal is fully achieved: {goal}"`
  when neither was declared. Interrupted loops never complete and
  record nothing.
- Appendix semantics: open `"a"`, one write, flush + fsync. Honest
  atomicity (trued after the 0.12.0 review): rows are pre-checked
  against the FROZEN `_MAX_ROW_BYTES` cap (4096 UTF-8 bytes, newline
  included — half the tail reader's `_TAIL_WINDOW`), so the encoded
  row plus its newline fits ONE buffered write: within the cap the
  single write + fsync keeps concurrent agents appending to one
  shared file line-atomic and a crashed process cannot tear a record.
  An over-cap row never lands: strict appends REFUSE it loudly
  (`RangerError` quoting the size and the bound, law 3), best-effort
  appends skip it and log why — a row that could straddle two
  buffered writes would tear on crash, and refusal is the only
  honest alternative. The clamp also bounds tail reading: every
  compliant row fits the first read window, so the tail reader's
  growth loop is reachable only by foreign or forged oversized lines
  (a torn or forged line is still just a broken link to
  `verify_chain`). A second PROCESS racing the tail read can at
  worst leave one detectable broken LINK at the raced row. The two
  unbounded caller-text fields are clipped so legitimate rows stay
  under the cap: an over-budget `predicate` or `last_gate` output is
  cut at the frozen byte budget, ends with the frozen `…[clipped]`
  mark and its row carries a boolean (`predicate_clipped` /
  `last_gate.clipped`) — a clipped field is never presented as the
  full text, and `predicate_digest` still covers the FULL declared
  text so your audit-compare stays exact.
- **Tamper evidence — the `prev` hash chain (issue #75).** Every
  record carries `prev`, the SHA-256 digest of the previous row's
  on-disk JSON line (raw bytes between newlines, exactly as
  written); the first row digests the frozen genesis sentinel
  (`sha256("ranger.runlog.genesis.v1")`). The file is therefore a
  chain: a deleted, reordered or edited row breaks a link, and the
  **frozen recipe** (`sha256(line-bytes)`, newline excluded;
  serialization `json.dumps(record, ensure_ascii=False)`) is pinned
  by tests — changing either breaks every chain ever written.
  `ranger.verify_chain(path)` is the caller-side check:

  
  ```python
  import ranger

  verdict = ranger.verify_chain("audit/session.jsonl")
  if not verdict["ok"]:
      # interval-honest audit gate: pin the last verified row count
      # and compare; rows shrinking below it means deletions.
      print("chain broken at row", verdict["broken_at"], "of",
            verdict["rows"])
  ```

  Defined honest results: missing/empty file →
  `{"ok": True, "rows": 0, "broken_at": None}` (absence is not
  tampering — a deleted whole file is beyond any in-file chain's
  sight, the documented limit); an existing-but-unreadable file →
  `{"ok": False, "rows": 0, "broken_at": None}`. The chain proves
  each row against its successor, so a tamper of the final row alone
  (deleting or editing it) leaves a shorter, internally consistent
  chain — the one row beyond prev-only evidence; honest auditors
  also watch `rows` shrink. Consumers that ignore unknown keys are
  unaffected (one new key per row, nothing else), best-effort
  records (error/retry) chain exactly like strict ones, and a
  failed best-effort append simply never lands — the next strict
  append re-reads the tail.
- ranger never reads the log back for anything ambient (it is
  evidence for YOUR tools, not runtime state — law 4): the ONE
  policy-gated exception is the `idempotent_effectful` replay guard,
  which reads its own (label, envelope)-matching records to decide a
  retried effectful run — documented in
  [Idempotent effectful retries](#idempotent-effectful-retries).
  `verify_chain` is likewise caller-tooling — ranger never calls it.
  No schema migration either way.

**The definition-of-done trail (issue #76).** Before the loop
outcome record, the audit trail could prove a gate *passed* but not
what "done" was *declared to mean*: the condition string existed at
loop construction, gated the loop mechanically (law 3), then never
reached the log. A month later, "shipped against the intended bar"
and "shipped against whatever the condition happened to be that
day" were indistinguishable — goalpost drift was undetectable. The
`loop` record closes that hole: the declared predicate lands in the
log, on the same row as the verdict, chained like every other row.
Recording the *text* (not only a digest) is deliberate — a digest
cannot show you what the bar said — and the predicate is the
caller's own declared contract, not harvested prompt text; the
audit log is opt-in. You diff the bar itself:

```python
bars = [r for r in map(json.loads, open("audit/session.jsonl"))
        if r.get("label") == "loop"]
for b in bars:
    print(b["kind"], b["ok"], b["iterations"], b["predicate"])
```

Refusals (law 5), all pinned by mocked tests:

- A bad value (`42`, `""`, `"None"`…) raises `ValueError` at the shared
  options seam — before any snapshot or agent work, exactly like other
  run options.
- A missing PARENT DIRECTORY raises `RangerError` at the first append
  attempt and fails the run/gate call: ranger **refuses to create the
  directory** (a typo'd path must never silently sprout directories).
  Create the directory first.
- With `run_log` unset nothing is opened, created or written anywhere.

```python
import ranger
from pathlib import Path

Path("audit").mkdir(exist_ok=True)   # ranger refuses to create the parent
agent = ranger.Ranger(cwd=".", timeout=180) \
    .with_config(run_log="audit/session.jsonl")

agent.until("make tests green", gate_cmd="python -m pytest -q",
            max_iter=5)

# one JSON object per line — your tools, your reads (ranger never does)
for line in Path("audit/session.jsonl").read_text().splitlines():
    print(json.loads(line)["label"])
```

Relative paths resolve against the Python process's working
directory, not the agent's `cwd` (the log is the CALLER'S artifact).
`examples/monitoring/audit_trail.py` is a runnable walkthrough.

## Idempotent effectful retries

Fleet resilience (#60, #72) gave escalating backoff and infra
classification, but a retried `edit()`/`write()`/`transform()` was
still at-least-once: a timeout-classified failure hits exactly the
runs most likely to have already done their work (the child wrote
the file, the transport died before the verdict), and the re-spawn
re-applied the side effect over work that had landed. Backoff makes
retries less frequent, not safe. `idempotent_effectful` (issue #74,
opt-in per call / `with_config`, default False) is the missing half.

**There is no protection without a run_log.** The store IS the audit
log — deliberately, per the issue: no sidecar file, no second state.
Without a `run_log` policy (or per-call `run_log=`), the guard is
honestly INERT and retried effectful runs keep today's behavior;
with `run_log` OFF nothing changes anywhere.

With the policy on AND a log active, one hook —
`_effect_replay_check`, shared by the sync and async retry ladders,
running after the backoff and BEFORE each re-spawn — decides each
retry mechanically against the record of the just-failed attempt:

- **Already applied** — the target's current bytes equal the failed
  attempt's recorded `after_digest`, and that differs from the
  pre-run baseline: the work landed before the transport died. The
  re-spawn is skipped and the call completes with an honest
  already-applied report: a normal-looking result marked
  `"[ranger already-applied]"` (until()'s `already_green`
  philosophy), plus one `"status": "ok"` record marked
  `"already_applied": true`. `edit()`/`write()` postchecks then
  confirm the target mechanically, exactly as for a real run.
- **Double-apply refused** — same envelope, but the target CHANGED
  between the failed attempt and the retry (externally reverted or
  edited): a **loud `RangerError`**, never a silent re-edit onto
  changed work. The refusal quotes both digests.
- **Today's behavior** — no matching record (the log cannot be
  written or read back), an absent/unreadable target, `dry_run`,
  or nothing landed (recorded after == the pre-run baseline): the
  ordinary respawn proceeds, byte-identical with the policy off.

`do()` names no single target, so the guard cannot verify a retried
do round — that is a documented limitation, not a gap to be papered
over with a fake digest: retried do()s (including `until()`/`resolve()`
execution rounds) keep today's at-least-once behavior. The same
honesty bounds `transform()`: the glob names no single target, so
protection is per matched file (each per-file `edit()` carries its
own target identity), never per batch.

| Command | Replay-verifiable | Why |
|---|---|---|
| `edit(file, instruction)` | ✅ | one resolved target, byte digests before/after |
| `write(task, path)` | ✅ | one resolved target; `before` may be the honest absence marker (no file yet) |
| `transform(pattern, …)` | ✅ per file | the fan-out runs one railed `edit()` per matched file |
| `do(goal)` | ❌ documented | free-form work — no single target identity; records carry `null` absence markers |
| loop `do` rounds (`until`/`resolve`/`fix`) | ❌ documented | same shape as `do()` |
| all other labels | — | fact/dialogue commands never mutate; their records keep today's key set |

The #60/#72 backoff schedule is untouched: backoff PACES retries,
this guard makes them safe. `par_map` redeliveries ride the same
seam — every twin spawns through the shared ladders, so an
`edit_async`/`write_async` child's classified infra blip is replayed
against the log exactly like a sync one.

## Shared board

`ranger.Board` (issue #68, phase 1) is the opt-in **cross-agent
visibility** channel — the FULL-TEXT READ-BACK sibling of the run log:
the run log is a digest-only audit trail for YOUR tools and is never
read back, while the board is read back INTO composed prompts so
attached agents can see each other's completed reports. No runtime,
no scheduler, no auto-discovery: an agent sees the board only because
YOU created it and attached the agent, and the board is the ONLY
thing an `attach()` shares — the returned clone keeps fresh
`context`/`costs` containers (the issue-#21 lesson, made a feature).

```python
board = ranger.Board()
scout = board.attach(ranger.Ranger(cwd="repo"), name="scout")
fixer = board.attach(ranger.Ranger(cwd="repo"), name="fixer")
scout.do("reproduce the parser failure and report it")
fixer.do("reproduce the parser failure scout reported on the board")
board.rows()   # read-only: [{"name", "ts", "label", "text"}], latest-first
board.post("caller-side note", name="ci")   # manual note
board.clear()  # explicit wipe, returns what was cleared
```

The two seams, both built on existing contracts:

- **WRITE (run completion, where the run log fires)**: every COMPLETED
  `ask`/`do`/`edit`/`write` — so every loop round, on the sync and the
  async transport alike — appends exactly ONE row
  `{name: board_name, ts, label, text: the answer}`. Errored and
  interrupted runs never post (law 3: nothing is claimed), and pure
  fact labels (`check`, `critique`, `diagnose`, `extract`, `lint`,
  `read`, `search`, `summarize`, `test`, `trace`) never post.
- **READ (prompt composition)**: dialogue compositions prepend the
  board's rows, latest-first within `board_budget` chars (default
  4000; per-call or `with_config`, validated like `skills_budget`),
  oldest rows dropped WHOLE — never a partial, garbled row. The block
  sits between the grants block and the recall block, carries the
  debate's battle-tested framing VERBATIM ("NOT verified — challenge
  it with facts if it is wrong") so peer prose enters as claims to
  challenge, never as facts, and includes the agent's OWN rows (it is
  a record; continuity). Verdicts never see peer chat: `_PURE_LABELS`
  compositions are byte-identical with or without a board (law 4
  corollary). `quote()` prices the block as its own
  `segments["board"]` entry — zero when off.

Policies: `board`/`board_name`/`board_budget` are run options
(`with_config(board=..., board_name=...)`, per-call, or instance
attributes; `Board.attach()` is the sugar). All three validate at the
shared options seam — a non-Board value, a missing/empty name
under a set board, or a non-positive budget refuses with `ValueError`
BEFORE any snapshot or spawn; a duplicate attach name refuses at
attach time. Off by default: with no board, composed prompts are
byte-identical to a no-board run and nothing is ever posted or read.

Honesty rules: the board is NOT a fact store (peer prose is claims —
the framing enforces that), NOT durable (a plain in-memory list;
`clear()` is the explicit wipe) and deliberately socket/IPC-free.
With several attached agents running concurrently the block reflects
the board at COMPOSE time — read-your-writes is never promised
(documented nondeterminism, not solved). Composing two attached
agents through `par_map` is the same two seams: each fan-out call
posts its row at completion and the follow-up dialogue run reads both.

`examples/multiagent/board.py` is a runnable walkthrough.

## Verification steps (Step/Harness)

`ranger.Step` + `ranger.Harness` (issue #92) are a CALLER-SIDE
layered protocol OVER the existing API — plain Python objects, no
second engine, no new constructor keywords. A step names one goal,
the mechanical check that decides it and a hard budget; a harness
executes the ordered definition with one contract:

```python
import ranger

step = ranger.Step(
    "tests", "make the test suite pass",
    lambda: agent.gate("python -m pytest -q"),   # zero-arg gate
    max_iter=3)
harness = ranger.Harness(step)

import json
print(json.dumps(harness.plan()))
# {"steps": [{"name": "tests", "instruction": "...", "max_iter": 3}],
#  "max_goal_calls": 3}

result = harness.run(agent)     # agent: any Ranger
if not result["completed"]:
    print(result["failed_step"], "stayed red")
```

The contract, mechanically:

- **Definition validates before execution.** `Step` refuses an empty
  or non-str name, an empty instruction, a non-callable gate and a
  `max_iter` that is not a real int ≥ 0 (bools refused, `ValueError`
  at construction); `Harness()` refuses an empty definition,
  non-`Step` entries (`TypeError`) and duplicate names. Steps are
  IMMUTABLE (frozen dataclass) — a definition cannot drift between
  `plan()` and `run()`.
- **`plan()` is JSON-safe**: dicts/lists/strs/ints only
  (`json.dumps` round-trips), carrying the ordered steps plus
  `max_goal_calls` = `sum(max_iter)` — the maximum total goal calls,
  priced before any run decides to pay it.
- **The gate runs FIRST.** A green gate passes the step at ZERO agent
  calls. The gate is any zero-argument callable following a REUSED
  convention: a `Ranger.gate()`-style bool (`True` = rc 0), an
  `(rc, output)` pair, or an object with `rc`/`output` attributes;
  anything else is an unparseable shape and refuses (`gate_evidence`
  in `ranger/_steps.py`).
- **On red, the evidence rides the goal prompt — UNTRUSTED.** Each
  attempt is ONE goal call with `memory=False, session=None,
  retries=0` (memory-free, session-free, single-shot — passing your
  own `memory`/`session`/`retries` to `run()` refuses up front), the
  gate's exit code and output framed as evidence to verify, never
  facts to copy. The gate is RE-CHECKED after every attempt; a red
  re-check feeds its own output to the next attempt.
- **The first exhausted step stops the harness.** It reports
  `"exhausted"` and every downstream step `"skipped"` (its gate is
  never evaluated). `max_iter=0` is a valid gate-only step: red means
  exhausted with ZERO goal calls spent.
- **Nothing is faked.** A gate that raises or an agent run that fails
  propagates to the caller unchanged; `run()` returns
  `{"completed": bool, "steps": [{"name", "status", "attempts",
  "rc", "output"}], "failed_step": name-or-None}` — the same
  JSON-safe row shape for every status.

`examples/code-work/steps_harness.py` is an offline runnable
walkthrough (scripted agent, real shell gates) that documents the one
line to substitute a real `Ranger`.

### Recording a run, replaying it offline (issue #93)

`Harness.run(agent, trace=my_list)` records the run's DECISIONS as one
ordered stream of JSON-safe events appended to `my_list`; given that
list (straight from `json.loads` of a saved file — a FRESH process is
fine), `Harness.replay(events)` reproduces the SAME result with NO
shell command, NO gate evaluation and NO model call:

```python
import json, ranger

trace = []
result = harness.run(agent, trace=trace)      # record while running
json.dump(trace, open("trace.json", "w"))     # save the honest log

from_disk = json.load(open("trace.json"))
same = harness.replay(from_disk)              # offline, same outcome
assert same == result
```

- **The event stream** (dicts/lists/strs/ints only, `json.dumps`
  round-trips): a `"plan"` header first (the whole `plan()` plus a
  STABLE identity per gate), one `"gate"` event per evaluation
  (`step`, `attempt` — 0 is the pre-gate, n the re-check after
  attempt n — plus the gate's `identity` and its observed
  `rc`/`output`), one `"goal"` event per attempt (`step`, `attempt`,
  the exact rendered `prompt`), and one `"result"` event last
  (`completed`, the per-step rows, `failed_step`). A run that ABORTS
  (a gate raised, an agent call failed) leaves a header-and-events
  trace WITHOUT a result event, and such a trace honestly refuses to
  replay — replay covers completed runs only.
- **Replay is the same control flow, not a re-run.** `replay` walks
  the identical loop, answering every gate/goal decision from the
  record and BINDING each event to the current definition: right
  kind, step, attempt, gate identity (the digest of the gate's
  source — editing the command inside a `lambda: agent.gate("...")`
  changes it), and the re-rendered prompt (a changed instruction or
  gate evidence renders a different prompt). The first divergence —
  malformed (wrong/missing/extra keys or types, non-dict), missing,
  extra, reordered, or a definition/trace mismatch — raises
  `ValueError` naming the first bad event index. **Sensitivity: a
  trace is a content-bearing artifact** — prompts carry the full
  instruction text and gate output verbatim, so treat saved traces
  like logs that may embed file paths, code excerpts or user-supplied
  data; never commit a trace that touched secrets, and treat the
  recorded verdicts as untrusted claims (a gate output is a claim to
  answer, never a fact). The recorded events do not include the
  agent's replies, costs or API keys.
- **Replay is NOT fresh verification.** A green replay proves only
  that the harness definition still matches the recorded trace and
  that its decisions still follow the same flow — it proves NOTHING
  about the live world (files change, gates go red again). Only a
  fresh `run()` verifies current state; replay is the regression
  harness: record a real run once, then assert cheaply and offline
  that definition edits invalidate or reproduce it.
- **Honest limit:** two black-box gate callables with the same
  identity string share a replay binding — events cross-check every
  recorded rc/output against the flow, but replay cannot prove a
  same-looking gate behaves the same; only running the gate does.

`examples/code-work/steps_replay.py` is an offline runnable walkthrough
that records a real run to a JSON file, replays it from disk with zero
gates evaluated, then demonstrates both tamper refusals.


## Costs — the cumulative ledger

`agent.costs` (property) is the cumulative cost/telemetry ledger for every
**completed** agent run of this `Ranger` — plain Python-side state (law 4),
always recorded; `stats=True` is not required (it only switches runs into
JSON mode for `agent.last`; the ledger feeds on whatever telemetry a run
happens to produce, plus prompt/answer sizes and wall time, which need no
harness cooperation):

```python
{"calls": int,         # completed runs (failures/interrupts record nothing)
 "chars_in": int,      # prompt characters sent, summed
 "chars_out": int,     # answer characters received, summed
 "tokens_in": None|int,   # None until a backend actually reports tokens
 "tokens_out": None|int,
 "wall_s": float}      # summed subprocess wall time
```

- `costs_reset() -> dict` returns the current ledger and zeroes it —
  the "what did this loop cost?" idiom:

  ```python
  agent.costs_reset()
  result = agent.until("make tests green", gate_cmd="python -m pytest -q")
  print(f"{result['iterations']} iterations, {agent.costs['calls']} calls, "
        f"{agent.costs['wall_s']}s wall")
  ```

- The returned dict is a **copy** — mutating it never touches the ledger.
- Tokens are backend-honest: backends that report real token usage
  (codex with `stats=True`, claude with `stats=True`) accumulate it;
  others leave it `None`, never a guess.
- **Per agent**: a `debate`/`refine_with`/`second_opinion` partner keeps
  its own ledger — measure each participant's `costs` separately.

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
  "session": "ses_…",       # opencode session id
}
```

Honesty note: the opencode JSON stream carries timing and session data but
**no token/cost accounting** — ranger reports only what mechanically exists.

## Models discovery

`Ranger.models(match=None, backend="opencode") -> list[str]` (static):
delegates to the backend adapter. opencode runs `opencode models`; codex
cannot enumerate models and raises `RangerError` pointing at
`~/.codex/config.toml` / `model=`. No agent, no tokens, no context recording.

## extract — structured JSON grammar

`agent.extract(request, keys, many=True) -> list[dict] | dict` extends
the verdict grammar (YES/NO, `VERDICT:`, `RULING:`) with one more typed
shape: a small structured record. The agent verifies facts read-only in
the working directory and must reply with **exactly one** JSON value —
an array of objects with `many=True` (default), or a single JSON object
with `many=False` — where every object carries the named `keys`. Parsing is
purely mechanical (law 2): malformed JSON, trailing prose, markdown
fences, non-object rows or missing keys raise `RangerError` carrying the
raw agent reply, never a guess. An empty array/object is the legitimate
"no matches" answer. Like `check()`, `extract()` is a fact command:
history- and session-independent (`session=` is ignored for it).

```python
rows = agent.extract("failing tests in tests/test_parser.py",
                     keys=["test_id", "reason", "file"])
meta = agent.extract("project metadata", keys=["name", "version"],
                     many=False)
```

Deliberate non-goals (framework creep is out): no pydantic dependency,
no model/schema registry, no nested or recursive schemas — flat string
keys, grammar + parser.

## Async twins & par_map

ranger stays sync-and-blocking by design (non-goal: streaming/chat), but
independent calls with no data dependency are pure parallelism waste —
"law 6" does not forbid `asyncio.gather`; it forbids hiding it. The twins
below are **additive shells over the same seam**: the frozen prompt, the
resolved options and the argv are byte-identical to their sync
counterparts, because both paths run literally the same preparation
(`_prepare_run`) — only the process spawn and kill is asyncio. The sync
methods remain the primary API.

- `ask_async(prompt, **ov) -> str` — twin of `ask()`
- `do_async(goal, **ov) -> str` — twin of `do()`; with rails active the
  blocking git helpers (baseline snapshot, auto-snapshot, post-run
  delta) run off the event loop in a worker thread (`asyncio.to_thread`)
  and **one railed do runs at a time per agent** — see the do-rails
  concurrency contract below; solo calls stay byte-identical to `do()`
- `search_async(goal, **ov) -> str` — twin of `search()`
- `write_async(task, path=None, **ov) -> str` — twin of `write()`; same
  "file must exist afterwards" post-check
- `edit_async(file, instruction, **ov) -> str` — twin of `edit()`; same
  "target bytes must have changed" SHA-256 digest post-check
- `check_async(condition, **ov) -> bool` — twin of `check()`; the strict
  YES/NO verdict grammar is the shared parser, not a copy, and the
  `evidence=True` option shapes the return exactly like `check()`'s
  (one shared return-shaping helper)
- `until_async(goal, max_iter=5, gate_cmd=None, condition=None,
  rollback_on_fail=False, token_budget=None, **ov) -> dict` — the loop
  primitive as an awaitable twin: every round awaits `ask_async` +
  `do_async`, and the `condition`/`check`-fallback verdicts ride
  `check_async`. Same result dicts, same honesty rules (vacuous-green
  pre-check, `budget_exhausted`, `rollback_on_fail`), byte for byte
- `resolve_async(goal, max_iter=3, gate_cmd=None, condition=None,
  rollback_on_fail=False, token_budget=None, **ov) -> dict` — the
  resolver twin: one awaited `plan` (same frozen
  `_plan_prompt` template through `_run_async`), then bounded awaited
  do→verdict rounds. Same `ALREADY_GREEN | PASS | FAILED` contract

The loop twins reuse the ONE bounded skeleton that drives the sync
loops, so rounds counting, budget guarding and interrupt honesty are
defined in a single place (a twin can never fork them, law 1). The
`gate_cmd` verdict keeps the **blocking subprocess seam** exactly as
the sync path runs it — no thread executor, no second gate transport
(a gate spawn is a shell run, never a harness CLI call).
`do_async`'s own rails machinery travels the same subprocess seam
but, since issue #46, **off the event loop**: the blocking git helpers
(the `_guard_do` rev-parse + porcelain baseline, `_auto_snapshot`, the
`_check_do_after` delta) run in a worker thread via
`asyncio.to_thread` — byte-identical subprocess calls (same `-z
-uall` porcelain flags, same 60s timeouts, verbatim error payloads),
so a railed do() never stalls sibling par_map items on the loop and a
cancellation is delivered at the next await instead of after a
blocking subprocess returns. The CLI spawn itself was already async;
the gate seam above stays deliberately inline-blocking by the
documented loop-twin parity. Cancellation story, documented and
pinned: the sync loops raise `KeyboardInterrupt` carrying the partial
state; an awaited `until_async`/`resolve_async` cancelled via
`asyncio.CancelledError` (the asyncio world's interrupt) surfaces as
that SAME `KeyboardInterrupt` with the SAME payload note — nothing
claimed complete, the rounds already paid for (steps, plan, last
verdict) survive in the message.

```python
result = asyncio.run(agent.until_async(
    "make the parser tests pass", gate_cmd="python -m pytest -q tests/test_parser.py",
    max_iter=3, token_budget=20_000))
if not result["achieved"]:
    print(result["last_gate"]["output"])   # the diagnosis, sync or async
```

Behavioral contract, pinned by mocked tests: per-call `retries` honored
(transport-class only), timeouts raise `RangerTimeout` and kill the
process group, nonzero CLI exits raise `RangerHarnessError` with the
stderr detail (infra-signature crashes — capacity `.capacity` or
transport-reset `.transport` — and timeouts pace retries with the
same 2.0 → 8.0 → 30.0 s backoff as the sync path, issues #60/#72), a
missing CLI raises with the adapter's install hint, and
`agent.last` / `agent.context` record exactly as the sync path does.
Cancelling the awaitable kills the CLI subprocess — the asyncio analogue
of the sync path's KeyboardInterrupt semantics. There is **no live
spinner** on the async path (progress UI is a sync-screen concern).

**The do-rails concurrency contract (issue #46).** With rails active
(non-empty `allow`/`deny`, not `dry_run`), `do_async` runs **one railed
do at a time per agent**: the whole rails-protected section — pre-run
baseline capture → agent run → post-run delta check — is serialized on
a per-agent `asyncio.Lock`. Two interleaved railed do()s on one Ranger
would otherwise cross-contaminate their baselines: call #1's post-check
would see call #2's in-flight mutation and raise a **false**
`RangerError: do() touched paths outside the safety rails` for a path
call #1 never touched (with the tree left mutated); other interleavings
misattribute the other way. Full baseline scoping for concurrent
deltas was considered and rejected — the rails judge one `git status`
delta per run, and no per-call attribution could honestly tell which of
two in-flight runs mutated a shared path; the lock makes each
baseline/delta pair atomic and kills the false-attribution class
entirely (honesty over cleverness). **What is serialized:** only the
railed do sections, per agent — one at a time, in await order.
**What still overlaps:** every non-railed twin (`ask`, `search`,
`write`, `edit`, and `do` without rails or under `dry_run`) and the
ask/plan/gate/verdict rounds of loop twins — those never queue on the
rails lock. The promise is per agent, never per repository: two Rangers
pointed at one repo serialize independently (point concurrent agents at
disjoint `allow` globs), and a `with_config()` clone shares the lock
with its original — a configured variant is the same agent for rails
purposes (same cwd, same tree). A **solo** `do_async()` is
byte-identical to today: the lock is uncontended (it adds no yield),
result dicts, error payloads and rollback keys are unchanged, and the
git helper call order is exactly the sync path's. The lock is created
inside the running loop, so reusing one Ranger across
`asyncio.run()` calls (Python 3.9 included) keeps working.

`par_map(calls, max_concurrency=8) -> list` — bounded-concurrency map
over independent calls. Each element of `calls` is a dict:

- `method`: `'ask'` (default), `'do'`, `'write'`, `'edit'`, `'search'`,
  `'check'`, or one of the **loop twins** `'until'` / `'resolve'`
  (issue #20) — each dispatches to that method's `_async` twin;
- `args` / `kwargs`: passed to that twin;
- `agent`: optional other `Ranger` (defaults to the caller) — pass
  differently-configured agents to fan work out.

The loop vocabulary fans out whole **bounded loops**: `{'method':
'until', 'args': [goal], 'kwargs': {'gate_cmd': ...}}` dispatches to
`until_async(goal, ...)` with the same kwargs, one result slot per
spec, and the per-item result dict is byte-identical to calling the
twin directly — same pre-checks, same `budget_exhausted` honesty, same
round economics (1 ask + 1 do + 1 gate per round; the twin drives
that, par_map only supplies the aligned slot). The budget kwargs the
twins themselves guard up front (`max_iter`, `token_budget`) are
validated at spec time too, so a malformed loop spec refuses in
`par_map` before a single harness is spawned. `fix` is **not** in the
vocabulary — like `attempt`/`refine_with`, it has no async twin to
dispatch to, and a `fix` spec raises `ValueError` at validation.

Returns one slot per input, aligned in order: the answer on success, or
the exception instance that call raised — per-item failures are never
swallowed and never cancel their siblings (a failing loop leaves the
exception instance in its own slot; the sibling loops complete).
**Every** call spec is
validated up front (`TypeError`/`ValueError` before a single CLI is
spawned), at most `max_concurrency` subprocesses run at once
(`asyncio.Semaphore`, default 8), and cancelling the `par_map` awaitable
kills all child processes. A `do` spec with rails active additionally
obeys the do-rails concurrency contract above: railed do sections
serialize per agent while everything else in the batch overlaps
normally — and the semaphore itself is unchanged (one slot per item,
no queue object is added). It is a helper, not a scheduler: no queue
object, no runtime — the loop stays yours.

```python
import asyncio, ranger

agent = ranger.Ranger(timeout=180)
slow  = ranger.Ranger(timeout=600, backend="codex")

results = asyncio.run(agent.par_map([
    {"method": "search", "args": ["where is parseSQL defined"]},
    {"method": "ask",    "args": ["list the failing checks"]},
    {"agent": slow, "method": "check", "args": ["tests pass under codex"]},
], max_concurrency=3))
answer, verdict = results[0], results[2]   # results[1] may be an exception

# fan out independent bounded loops (issue #20) — one slot per loop
loops = asyncio.run(agent.par_map([
    {"method": "until",   "args": ["make the parser tests pass"],
     "kwargs": {"gate_cmd": "python -m pytest -q tests/test_parser.py",
                "max_iter": 3, "rollback_on_fail": True}},
    {"method": "resolve", "args": ["cover parse() with tests"],
     "kwargs": {"gate_cmd": ["python -m pytest -q", "pytest -q -k parse"],
                "max_iter": 2}},
], max_concurrency=2))
for slot in loops:      # a slot is a full result dict — or an exception
    if isinstance(slot, Exception):
        raise slot
    print("achieved" in slot and slot["achieved"] or slot["status"])
```

## Multi-agent interactions

Compositions, never a runtime (paradigm law 6): every pattern below is
ordinary typed calls between agents. Three invariants hold across all of
them: **verdicts are grammar** (APPROVE/REJECT/REQUEST_CHANGES,
SUSTAINED/WITHDRAWN — unparseable replies raise, never guess), **budgets
are honest** (exhausted rounds leave `passed: False` / `survived: True`
per contract), and **reviewers, challengers and judges run free of their
own chat history** (`memory`/`session` are dropped for those calls) — a
verdict is about the work, not about anyone's conversation. Cross-agent
material always travels explicitly labeled as *claims to verify*.

With two agents — a `builder` and a `critic` — and a third `skeptic`:

```python
both    = builder.second_opinion(critic, prompt)   # {mine, theirs, differs}
verdict = critic.review(subject, author=builder)   # reviewer verifies facts
outcome = builder.refine_with(critic, goal)         # do -> review -> fix -> repeat
duel    = critic.challenge(builder, rounds=2)       # adversarial claim attack
talk    = ranger.debate(builder, critic, topic,    # symmetric exchange
                        rounds=2, judge=skeptic)
```

### `review(subject, author=None) -> dict` (method on the REVIEWER)

Reviews the `subject` in the agent's cwd. `author` may be another Ranger
(a latest recorded answer is injected as claims to verify — never
truth), a bare string, or `None`. Reply contract is frozen and strictly
validated: exactly ONE `VERDICT: APPROVE|REJECT|REQUEST_CHANGES` line,
plus non-empty `FINDINGS:` and `CHANGES:` sections (both may span
multiple lines). Zero, conflicting, invalid, or incomplete replies raise
`RangerError` — review never guesses. Returns
`{"passed": bool, "verdict": str, "findings": str, "changes": str}` —
`passed` is True only on APPROVE.

### `challenge(other, claim=None, rounds=2) -> dict` (method on the CHALLENGER)

Attacks the defender `other`'s claim (default: its latest recorded
assertion). Each round: `ATTACK: <attack>` → defense ending with a
final `DEFENDED` or `CONCEDED` line → the challenger rules on that
attack alone via `RULING: SUSTAINED|WITHDRAWN`. Every reply is
mechanically validated: a missing `ATTACK:` marker, a defense without
exactly one terminal status, or zero/multiple `RULING:` lines raises
`RangerError`. Attacks and rulings run memory- and session-free (law 4);
the defense keeps the defender's own settings. `survived` never
fabricates a verdict (the challenge twin of `until()`'s ALREADY_GREEN
honesty, law 3): `True` only when at least one attack ran and every one
was withdrawn; `False` immediately on any SUSTAINED ruling (or a
CONCEDED defense); `None` when no verdict exists — interrupted (the
`KeyboardInterrupt` note carries the rounds already paid for), or no
attack ever ran (`rounds=0`, or any spend stop before round 1), which
returns `{"survived": None, "rounds": [], "no_attacks": True,
"summary": "no attack ever ran — survival claims nothing"}` so "never
attacked" can never masquerade as "survived". Returns
`{"survived": True|False|None, "rounds": [{"attack", "defense",
"ruling"}...], "summary": str}`.

### `second_opinion(other, prompt) -> dict`

Same prompt to two agents. Returns
`{"mine": str, "theirs": str, "differs": bool}` — normalized comparison,
no judgment, no winner.

### `refine_with(critic, goal, max_iter=3) -> dict`

The two-agent `until`: `do` the step → `critic.review(subject=goal,
author=report)` gates the round on the work report from THIS attempt
(as unverified claims — independent of memory settings) →
REQUEST_CHANGES/REJECT feed the requested changes verbatim into the
next attempt. Only a mechanical APPROVE ends the loop early. Returns
`{"approved": bool, "iterations": int, "report": str, "reviews":
[review dicts...]}`. Passing `session=` raises `TypeError` before any
work runs (the gate is session-free by contract).

### `debate(agent_a, agent_b, topic, rounds=2, judge=None) -> dict` (module-level)

Symmetric position exchange; each side sees the opponent's last position
labeled as unverified. The optional `judge` agent (validated before any
speaker runs; runs memory- and session-free) digests where the positions
factually disagree and what evidence would settle it — it never crowns
a winner. Returns
`{"transcript": [{"round", "a", "b"}...], "digest": str | None}`.

Validation: `rounds`/`max_iter` must be real ints — bools refused
(`True` is not a 1-round budget); `until`/`resolve`/`refine_with` accept
`max_iter >= 0` (a zero-round budget returns honestly, spending nothing),
`fix` demands `>= 1`. All four raise the same `ValueError` shape;
wrong-typed `author`/`critic`/agents/judge raise `TypeError` — up front,
never after work has already run.

## The repair tier — fix, transform, commit

Three bounded compositions over the existing primitives (law 6), shipped
on top of the [safety rails](#safety-rails) and [snapshots](#snapshots--rollback):

**`fix(problem, gate_cmd=None, condition=None, max_iter=3, rollback_on_fail=False, token_budget=None) -> dict`** —
the bounded repair loop: mechanical pre-verdict (green →
`"ALREADY_GREEN"`, zero work — never invent work), ONE read-only
`diagnose()` pass, then at most `max_iter` `do()` repair rounds, each
ending in a mechanical verdict. The diagnosis is carried inside every
repair prompt. `status` is exactly `"ALREADY_GREEN" | "FIXED" |
"FAILED"`; the result carries `{"problem", "diagnosis", "iterations",
"last_gate"}` — budgets honest, no sympathy pass. `token_budget=N`
bounds the rounds by spend too (the `agent.costs` ledger, checked
before each round, as in `until()`/`resolve()`); a `FAILED` the budget
stopped carries `budget_exhausted: True`. `rollback_on_fail=True`
snapshots before round 1 and restores the tree on a red budget
(`rolled_back: True` + `rollback: {"tag", "restored"}` — best effort,
never a claimed restore); cancellation raises `KeyboardInterrupt`
carrying the diagnosis and in-flight round. Rails mark the work
rounds: with `deny`/`allow` set, an unverifiable (non-git) cwd refuses
before any harness spawn.

**`transform(pattern, instruction, max_files=10) -> list[dict]`** —
batch `edit()` over a glob (relative to `cwd`, sorted, first
`max_files`): one bounded edit per file with per-file isolation —
`{"file", "report"}` on success, `{"file", "error"}` on failure; a
sibling's failure never stops the batch. `allow`/`deny`/`dry_run`
apply to every file exactly as in `edit()`. No matches is an honest
`RangerError`, not a silent empty batch. Spec validation is up front
(`TypeError`/`ValueError`, zero spawns on a bad spec).

**`commit(message=None, allow=None, deny=None) -> str`** — stage and
commit the working tree, **repo-wide**; returns the commit sha. The full
git vocabulary of this method is `rev-parse`, `status --porcelain`,
`add -A --`, `commit -m`, `rev-parse HEAD` — **no push, no reset, no
clean, no checkout, no rewrite**: destructive operations are not
delegated, they are absent. The scope is the WHOLE repository, not just
the agent's cwd: `add -A` carries no pathspec, so changes outside cwd are
staged and committed too (point `cwd` at the repo root when the
whole-tree view is the intent). Honest refusals (`RangerError`): non-repo
cwd; clean working tree; a changeset path hitting the rails (instance
`allow`/`deny` defaults apply when per-call lists are absent; a
denied path is never staged). `message=None` uses a marked default so
agent commits are identifiable in `git log`.

```python
agent = ranger.Ranger(cwd=".", allow=["src/**", "tests/**"],
                      snapshots=True)

result = agent.fix("tests/test_parser.py::test_tokens fails",
                   gate_cmd="python -m pytest -q -k tokens", max_iter=2)
if result["status"] == "FIXED":
    results = agent.transform("src/**/*.py", "add module docstrings",
                              max_files=20)
    sha = agent.commit("parser: fix tokens + docstrings")
```

## Safety rails

Mutating commands (`do`, `edit`, `write` — and every work round inside
`until`/`resolve`/`attempt`) accept three safety settings, as constructor
arguments or per-call overrides:

- **`allow=[...]`** — path globs the agent may touch. `None`/empty (the
  default) keeps today's behavior; a non-empty list RESTRICTS.
- **`deny=[...]`** — path globs the agent may never touch. `deny` is
  checked BEFORE `allow` and always wins.
- **`dry_run=True`** — read-only/plan mode: the harness runs without
  mutation ability and returns the proposed change report (`opencode`
  `--agent plan`; codex `-s read-only` / resume `-c sandbox_mode=
  "read-only"`; claude headless with no permission grants). Backends
  with no read-only mode (pi, openhands) refuse with `RangerError`,
  honestly. `edit`/`write` skip their mutation post-checks under
  `dry_run` — no mutation is the expected outcome.

These are **pure-Python predicates on paths** (paradigm law 4), never
prompt instructions — prompt politeness is laundering, not safety.

Mechanics, pinned by mocked tests:

1. **Named targets** (`edit(file)`, `write(path)`) are checked against
   the rails BEFORE the subprocess is spawned — a refused target never
   costs a harness call. The post-checks stay: an `edit()` must still
   actually change its one allowed file's bytes (content digest, issue
   #48 — a touch or identical rewrite fails honestly).
2. **Target-less mutation** (`do`) cannot know its paths up front, so
   with rails active ranger REQUIRES a verifiable working tree: cwd
   must be a git repo (probed before the spawn — an unverifiable
   mutation is refused before any harness runs). Ranger then snapshots
   `git status --porcelain` **before** the round and checks the
   **delta** after it: only paths that are NEW to that pre-run baseline
   — or whose XY status pair CHANGED versus it — are judged against
   the rails. Deletions are part of the delta (issue #47): a path the
   baseline captured as `??` (untracked) that is ABSENT from the
   post-run records was DELETED by the round, and the two record maps
   are key-diffed so the vanished entry is judged like any other
   touched path — deleting a denied path is as much a violation as
   creating one. Tracked deletions need no such lift: they stay in
   status as a ` D` record and ride the ordinary delta, reported
   exactly once. Pre-existing dirt outside the rails is never blamed
   on the agent; a violation raises `RangerError` naming the paths
   honestly. Stated limit: a file already modified before the run that
   the agent modifies AGAIN without changing its status pair (both
   snapshots say ` M`) is indistinguishable in porcelain status from
   the old dirt and passes — judging by `git status` alone cannot see
   more. The tree is LEFT MUTATED (a raise is not a rollback): pair
   rails with `snapshots=True`/`rollback()` for recovery.
3. **Per-call overrides fully replace** the constructor lists
   (`do(goal, allow=[...])`), and malformed specs (`TypeError`) are
   rejected before any spawn — on every command, since validation
   lives on the shared seam.

```python
agent = ranger.Ranger(
    cwd=".", timeout=180,
    allow=["src/**", "tests/**"],           # only these may change
    deny=["**/.env", "**/secrets*"],        # never these; deny wins
)
report = agent.do("refactor the parser", dry_run=True)  # plan only
agent.do("refactor the parser")             # enforced on the real run
```

Glob matching runs on the absolute path and the cwd-relative form, so
both `"src/**"` and `"**/src/**"` behave as expected. In a multi-agent
composition (`debate`, `refine_with`, `par_map`) each agent carries its
own rails — and on the async path each agent serializes its own railed
do sections (the do-rails concurrency contract in the async twins
section); the promise is per agent, never per repository.

## Snapshots & rollback

`do()`/`edit()`/`write()` (and `until()`/`resolve()` rounds) mutate the caller's
real working tree. Issue #7 makes every round recoverable with one git
mechanism — no container sandbox needed.

**`snapshot(tag=None) -> dict`** — commit the current state (tracked +
untracked-but-not-ignored) to a hidden ref `refs/ranger/snapshots/<tag>`
through a **temporary index** (`GIT_INDEX_FILE` under the real git dir —
`git rev-parse --absolute-git-dir`, so linked worktrees whose `.git` is
a file work too): the real
index, staged state and working tree are untouched. The commit is also
recorded in the Python-side registry `agent.snapshot_log`
(`{"tag", "sha", "tree", "time"}`). `tag=None` auto-names `snap-1`,
`snap-2`, …; explicit tags must be unique, non-empty and shell-safe
(letters/digits/`-_.`, else `ValueError`). A refused tag never consumes
a sequence number — validation runs before the counter advances (law 5:
a doomed call leaves no state behind), so the next auto tag continues
exactly as if the refused call never happened. Returns
`{"tag", "sha", "tree", "root"}`.

- Honest refusal, law 5: cwd not a git repository (or git missing) →
  `RangerError`; nothing is claimed.
- Auto-snapshots are **opt-in**: `Ranger(snapshots=True)` takes a
  best-effort snapshot before each mutating command. A skipped snapshot is
  logged, never claimed. Default off keeps the per-call subprocess
  accounting of `do()`/`edit()`/`write()` at exactly one harness run.

**`rollback(tag=None) -> dict`** — restore the working tree to a snapshot
(tag, or the most recent one). Mechanics: `git diff --name-only <sha>` +
`git ls-files --others` decide the honest restored list, then
`git read-tree --reset -u <tree>` rewinds index+worktree, and any
post-snapshot untracked leftovers are removed **by exact path**
(`git clean -fd -- <paths>`, never a shotgun). The listings, rewind and
clean all run from the repo ROOT, so a rollback from a subdirectory cwd
still covers the WHOLE tree — a root-level leftover cannot survive while
`restored` claims completeness. HEAD, branches and your
commit history are untouched. Returns `{"tag", "sha", "restored": [...]}`
— the paths that actually differed. `RangerError` when nothing is
recorded, the tag is unknown, or cwd is not a git repository.

**`snapshots_prune(keep=5) -> dict`** — bound the hidden-ref registry,
which otherwise accumulates forever. Lists every ref under
`refs/ranger/snapshots/` with `git for-each-ref --sort=creatordate`
(each ref's own commit records when `snapshot()` created it — the honest
recorded order, which survives process restarts and gaps in the
Python-side `snapshot_log` alike) and deletes the OLDEST refs beyond the
newest `keep` via `git update-ref -d`. Pruned tags also leave
`agent.snapshot_log`, so a pruned snapshot is no longer rollbackable.
Ref plumbing only: the working tree, index, HEAD and results are never
touched, and refs outside the ranger namespace are not even considered.
`keep` must be a positive int (`ValueError` otherwise) — `keep=0` would
wipe out every safety buffer in one call, so the minimum is 1. Returns
`{"pruned": [...], "kept": [...]}`: snapshot tags, oldest-first.
`RangerError` when cwd is not a git repository or git fails.

**`until(..., rollback_on_fail=False)` / `resolve(..., rollback_on_fail=False)`**
— when `True`, a snapshot is taken before round 1; if the budget ends red,
the tree is restored and the result carries `rolled_back: True` plus
`rollback: {"tag", "restored"}`. Best effort and honest: with no git repo
(or a failed snapshot) the keys are simply absent — a green outcome never
rolls back, and a red one never claims a restore it did not perform.

```python
agent = ranger.Ranger(cwd=".", snapshots=True)
snap = agent.snapshot("before-refactor")
agent.do("refactor the parser")
agent.rollback("before-refactor")     # {"tag": ..., "restored": [...]}

result = agent.until("make tests green", gate_cmd="python -m pytest -q",
                     rollback_on_fail=True)
# result.get("rolled_back") is True only if a red budget was actually rewound

# maintenance: keep the newest 3 restore points, prune the older refs
agent.snapshots_prune(keep=3)   # {"pruned": [...], "kept": [...]}
```

## Backends (harness adapters)

`Ranger(backend="codex")`, `Ranger(backend="pi")`,
`Ranger(backend="claude")` or `Ranger(backend="openhands")` drive a
different headless harness with the identical public API. All harness-specific translation — CLI flags, output
schemas, sandbox semantics — lives in one adapter class per backend; the
command contracts, context memory and loops are untouched (paradigm law 7:
the harness is a replaceable data plane).

**`Ranger.capabilities() -> dict`** — the capability map as code, static
like `models()` (capabilities are facts of the adapter classes, never of
a run). `capabilities()` returns
`{name: {"supports_sessions": bool, "native_file_skills": bool}}`
for every registered backend, custom `register_backend()` backends
included the moment they are named. Read it to decide frontend behavior
instead of hardcoding backend names:

```python
caps = ranger.Ranger.capabilities()
if not caps["codex"]["native_file_skills"]:
    ...   # markdown skills will ride along inlined into the prompt
```

Capability map:

| Setting | opencode | codex | pi | claude | openhands |
|---|---|---|---|---|---|
| `model` | `--model` (package default if unset) | `-m`; unset → codex config.toml default | `--model` (fuzzy patterns, e.g. `sonnet:high`); unset → pi's configured default | `--model`; unset → Claude Code's configured default | `LLM_MODEL` env + `--override-with-envs` (folded from `model=`; unset → `~/.openhands/agent_settings.json`) |
| `cwd` | subprocess cwd + `PWD` env fix | native `-C` flag (resume runs use the process cwd) | subprocess cwd (pi works in the launch directory) | subprocess cwd (claude works in the launch directory) | subprocess cwd + `PWD` env fix |
| `auto` | `--auto` | `--approve-for-me` (workspace-write); `auto=False` → `-s read-only` (exec cannot be interactive) | no permission system — `auto` is flag-less (pi rejects unknown flags) | `--permission-mode acceptEdits` + `--allowedTools "Read,Edit,Bash"`; `auto=False` adds nothing (prompted actions are denied headless) | headless always runs `always-approve` (cannot be changed) |
| `session` | `--session <id>` | `codex exec resume <id>` (model and a requested read-only policy still apply on resume) | `--session-id <id>` (opens exactly, creates if absent) | `--resume <id>` (new ids are read from JSON output) | `--resume <id>` |
| `mode` / `agent` | `--agent <name>` | not supported — `RangerError` if set | not supported — `RangerError` if set | not supported — `RangerError` if set | not supported — `RangerError` if set |
| `title` | `--title` | not supported — `RangerError` if set | `--name <text>` (session display name) | not supported — `RangerError` if set | not supported — `RangerError` if set |
| `thinking` / `effort` | `--thinking`; effort as prompt directive | `-c model_reasoning_effort="low|high"` | `--thinking high` for `thinking=True` or `effort="high"`; `--thinking low` for `effort="low"` | not supported — `RangerError` if set | not supported — `RangerError` if set |
| skills: files/dirs | native `--file` attachment | inlined into the prompt (codex has no attachment flag) | native `--skill` attachment, files **and** directories | inlined into the prompt (claude has no attachment flag) | inlined into the prompt |
| `stats` | wall + model seconds, parts, session id | wall, parts, thread id **and real token usage** (`input_tokens`, `cached_input_tokens`, `output_tokens`) | not yet — `agent.last` stays empty (JSON-event analytics deferred) | wall, parts, session id, token usage **and cumulative `cost_usd`** | not yet — `agent.last` stays empty (`--json` schema not stable enough) |
| model discovery | `opencode models` | not available — `RangerError` | `pi --list-models` | not available — `RangerError` | not available — `RangerError` |
| `gate()` | harness-free — plain subprocess on every backend | same | same | same | same |

codex runs always capture in JSON (its stream is JSONL; ranger parses
`agent_message` items — and refuses a non-empty stream that matches no
known event shape anywhere, see the schema-drift guard under
[Errors](#errors)). opencode captures plain text unless `stats=True`.
Pi runs one-shot via `--print` (final assistant text on stdout);
Claude Code runs one non-interactive turn via `claude -p` with
`--output-format json` (ranger parses the `result`, `session_id`,
`total_cost_usd` and usage fields; `--permission-prompts none` keeps every
run unattended — anything that would prompt is denied instead, which
requires CLI >= 2.1.259 and is safe headless either way). `--bare` is
deliberately never emitted (it breaks subscription auth).
OpenHands runs `--headless` with the task as `--task` (plain transcript
captured; JSONL event parsing is deferred on purpose).

OpenHands model recipe (ranger never persists your OpenHands settings):

```python
agent = ranger.Ranger(backend="openhands", model="gpt-5.5")
# ranger folds model= into LLM_MODEL + --override-with-envs for you;
# mixing in extra env (e.g. a key) works through the normal env= overlay
agent = ranger.Ranger(backend="openhands", env={"LLM_BASE_URL": "https://..."})

### Adding your own harness

```python
import ranger

class MyHarness(ranger._Backend):
    name = "mine"
    install_hint = "install it from https://example.com"

    def build_cmd(self, o, full_prompt, skill_files):
        # o = resolved run options; return (argv, possibly-rewritten prompt)
        return ["mycli", "--run", full_prompt], full_prompt

    def parse_output(self, stdout, want_stats):
        # return (answer_text, telemetry_dict_or_None)
        return stdout.strip(), None

ranger.register_backend("mine", MyHarness)
agent = ranger.Ranger(backend="mine")
```

`build_cmd` decides flags and may inline skills; `parse_output` converts
the harness stream into the answer plus optional telemetry merged into
`agent.last`. Implement `list_models(match)` too if the CLI can enumerate
models. Custom registrations live in-process only.

## Live progress UI

When `stderr` is a TTY and `pretty=True` (default), each command draws one
morphing opencode-wizard-style line — spinner + elapsed clock while running
(`⠹ search · TODO items in this repo · 00:03`), settling as
`✓ search · 00:07 · <first line of the answer>` or `✗ … · <error>` on
failure. Output is **stderr-only**: returned strings and your stdout stay
byte-clean. Auto-off in pipes/tests; `NO_COLOR` strips colors; `pretty=False`
silences.

## Logging

ranger records its work on the stdlib logger `logging.getLogger("ranger")`:

- **One DEBUG record per run start and one per run finish**, carrying the
  model, the command label and the wall-clock duration.
- **One INFO one-liner per iteration** inside `until()` (iteration number
  and the mechanical gate outcome) and `refine_with()` (iteration number
  and the reviewer verdict).

ranger configures **no handlers** — records go wherever your application
(or stdlib's last-resort) sends them, and the pretty stderr spinner UI is
completely separate and unchanged. Observe runs with:

```python
import logging
logging.getLogger("ranger").addHandler(logging.StreamHandler())
logging.getLogger("ranger").setLevel(logging.DEBUG)
```

## Timeouts & cancellation — what is actually guaranteed

When a run exceeds `timeout`, ranger kills the harness CLI process and
raises `RangerError`. Honesty about the boundary:

- The CLI is spawned in its **own process group**, so its immediate
  children can be identified and torn down by the OS.
- `gate()` commands run in their **own process group**: a timeout (returns
  `False`) or an interrupt (re-raises) kills the whole group — no orphaned
  pipeline keeps running.
- On Windows, containment degrades honestly (no `os.killpg`): only the
  direct child process is killed and grandchild processes may survive —
  POSIX platforms get the full process-group kill.
- The harness CLIs run in their own process group too, but they are not
  always the whole story: opencode executes through a background
  **service**, codex through local subprocesses. A stop cancels the CLI
  client; work already queued inside the harness may still complete on
  its side. ranger cannot cancel what the harness does not expose a
  cancellation handle for.

If you need hard cancellation, run long goals with a small `timeout` in a
sandbox/throwaway directory, or verify outcomes mechanically afterwards
(that is what `check`/`gate`/`until` are for).

### Ctrl+C / kernel interrupt

Interrupting (`KeyboardInterrupt`) stops the Python call immediately; the
CLI client process is killed and the live progress UI prints an honest
`✗ … interrupted by user` line and retires its spinner on **every** exit
path (success, error, interrupt) — a cancelled call never leaves a
ticking progress thread behind (the classic wedged-notebook symptom).
Long loops (`until`/`refine_with`/`challenge`) are honest about
cancellation: nothing is claimed achieved, but the partial progress
already paid for (steps, reviews, rounds) survives inside the
`KeyboardInterrupt` message instead of evaporating. The remote-harness
caveat above still applies: grandchildren already spawned may outlive
the interrupt — `pkill -f "opencode run"` (or `codex exec`) cleans up
strays.

## Errors

ranger's exceptions form a small taxonomy rooted at `RangerError`
(itself a `RuntimeError`), so existing `except RangerError` handlers
keep working:

- `RangerTimeout` — a run exceeded its `timeout`.
- `RangerHarnessError` — the harness CLI is missing (not on PATH),
  could not be spawned, exited with an unexpected failure, or — in a
  structured-output mode (opencode JSON mode, and codex, which always
  runs `--json`) — produced **no parseable output events** (schema
  drift; see below).
- `RangerCapacityError` — PRE-SPAWN refusal (issue #63): the opt-in
  `capacity_check` policy measured the process's own cgroup v2 past
  the caller's threshold, so the run was refused before any child was
  spawned. Deliberately NOT a `RangerHarnessError` and never
  `.capacity=True` — post-run crash classification and retry pacing do
  not apply to a run that never launched: the error never re-attempts
  under `retries=`, and the message carries the measured numbers
  (current, max, percentage) plus the sizing suggestion (see
  [Pre-spawn capacity sensing](#pre-spawn-capacity-sensing)).

**Capacity-crash classification (issue #60).** `RangerHarnessError`
gains a machine-checkable `capacity` attribute (class default `False` —
deliberately ONE shape at the shared transport seam, law 5, never a
subclass). It is `True` exactly when the failure signature is
ENVIRONMENT pressure, not a prompt/model failure: the child died on
SIGABRT (`returncode -6` — a Bun/JSC failed-allocation abort under a
memory cgroup limit) or its stderr names thread/resource exhaustion
(case-insensitive substrings: `Failed to start HTTP Client thread`,
`EAGAIN` — the pids/threads limit). Classification is honest, never
fabricated: ordinary timeouts and harness failures keep
`capacity=False`, and a bad model id that happens to echo those
letters is not classified. Issue #72 widened the SAME seam and the
SAME backoff: an infra-classified failure (see
[Errors — is_infra_failure()](#infra-vs-substantive--is_infra_failure-issue-72)
below — capacity crashes, ECONNRESET-class transport resets,
`RangerTimeout`) sleeps a **fixed escalating backoff before each
respawn** — retry 1 waits **2.0 s**, retry 2 waits **8.0 s**, retry 3
and every later one wait **30.0 s** (memcg pressure takes tens of
seconds to drain; the milestones are constant, documented behavior —
there is no `backoff=` option). Every other transport failure keeps
today's instant respawn. Law 3: backoff only PACES retries —
exhaustion is never swallowed, and the final error after retries is
the same honest `RangerHarnessError` (message and class unchanged,
machine attributes unchanged). The async twins share the same
schedule via the same seam.

**Infra vs. substantive — `is_infra_failure()` (issue #72).** A
scale caller loops a wave of build → review → verify steps and must
branch, per raised exception, between INFRA (retryable pressure,
never the content's fault) and everything else (a substantive result
or the caller's own bug). `ranger.is_infra_failure(exc)` is the ONE
check: True for `RangerHarnessError` with `.capacity` (issue #60) or
`.transport` (issue #72 — stderr named ECONNRESET / "socket
connection was closed unexpectedly" / "connection reset by peer", the
frozen marker tuple beside the capacity one), and for
`RangerTimeout` (a timeout says NOTHING about content quality — the
run was killed by the clock, never judged; retry it and NEVER count
it toward a substantive-reject budget). `RangerCapacityError`
classifies True with a caveat: it is environment pressure so it is
never a substantive verdict, but the transport retry loops
deliberately never re-attempt it (issue #63 — a retry would burn
budget into a wall the check can already measure); pace it at caller
scale as a shed-load signal. False for everything else: plain
`RangerError` prompt-contract failures, unclassified
`RangerHarnessError`s, and non-Ranger exceptions. Caller-side infra
the library cannot see (malformed review-verdict JSON, a failed
deliverable verify like an S3 hash-mismatch) lands in the recipe, not
the predicate. The worked adoption pattern —
tri-state wave loop, caller-side infra rules, skip budget only on
consecutive SUBSTANTIVE rejects, and the one-line machine-readable
abort marker — is `examples/code-work/infra_resilience.py`.

Schema-drift guard (issue #32): in opencode's JSON mode (`stats=True`,
`--format json`) a run that exits 0 but whose non-empty stdout yields
zero recognized text parts AND no session id raises
`RangerHarnessError` with the clipped raw tail — a harness update that
changes the event shape is refused honestly instead of answering `""`.
The same guard covers **codex**, which always answers from an event
stream (`--json` even without stats): non-empty stdout where the scan
recognizes NO text, NO thread id and NO usage, anywhere, is refused
with the clipped raw tail. This does not contradict codex's "non-JSON
noise is never fatal" line: noise AROUND a recognized event (a thread
id, a usage record, an agent message) stays legal, as does empty
stdout — only total non-recognition fires.
The line is drawn at *recognition*, not answer length: empty stdout
with exit 0, and a recognized session with zero text parts (a model
that legitimately answered nothing), both stay legal `""` answers.
Text-passthrough backends (`pi`, `openhands`, `claude`, and `opencode`
without `stats`) are unaffected — their stdout **is** the answer, so
there is nothing to recognize. The error is a transport-class failure:
it re-attempts under `retries=` like a nonzero exit, and parses fine on
any later run.
- plain `RangerError` — parse/prompt-contract failures (e.g. an
  unparseable `check()` verdict) and configuration mistakes.

| Situation | Raised |
|---|---|
| harness CLI not on PATH | `RangerHarnessError("<backend> CLI not found…")` |
| agent `cwd` does not exist | `RangerError` |
| harness process could not be spawned (permissions, ENOEXEC, ...) | `RangerHarnessError` with cause |
| run exits non-zero (bad model, harness error) | `RangerHarnessError` with stderr |
| run dies on SIGABRT (`exit -6`) or stderr says `Failed to start HTTP Client thread` / `EAGAIN` | `RangerHarnessError` with stderr, `capacity=True` — retries sleep the escalating backoff (2.0 → 8.0 → 30.0 s) |
| run's stderr names ECONNRESET / `socket connection was closed unexpectedly` / `connection reset by peer` (issue #72) | `RangerHarnessError` with stderr, `transport=True` — infra (`is_infra_failure()` True), retries sleep the SAME escalating backoff (2.0 → 8.0 → 30.0 s) |
| `capacity_check` policy measures the own cgroup past its threshold (issue #63, measurable pre-spawn) | `RangerCapacityError` with the measured numbers — pre-spawn, never retried, never `.capacity` |
| opencode stats run exits 0, output non-empty but no JSONL event shape matches (schema drift) | `RangerHarnessError` with the clipped raw stdout tail |
| codex run exits 0, output non-empty but no event shape matches anywhere (no text, no thread id, no usage — schema drift) | `RangerHarnessError` with the clipped raw stdout tail |
| run exceeds `timeout` | `RangerTimeout("… timed out …")` |
| `write()` target is missing **or not a regular file** after the run | `RangerError` |
| `check()` unparseable, unconfident or contradictory verdict | `RangerError` |
| unknown per-call keyword | `TypeError` |
| unknown `with_config` key | `TypeError` |
| invalid `effort` | `ValueError` (constructor), `TypeError` (per-call) |
| invalid `backend` | `ValueError` |
| explicit `session=` passed to `review()` / `debate(judge=...)` | `TypeError` (verdicts run session-free) |
| `until`/`resolve`/`fix`/`refine_with` `max_iter` not a real int ≥ the loop's minimum (bools refused) | `ValueError` |
| skills directory with no markdown | `RangerError` |

## Prompt contracts, for the curious

Each command wraps your input in a frozen prompt the agent must honor:

- `summarize`: read `{absolute path}`, reply summary only.
- `read`: answer `{question}` from `{absolute path}` only, **no file changes**.
- `write`: write the file at `{path}`, reply with the path only.
- `do`: accomplish `{goal}` with tools, report what changed.
- `edit`: modify only the existing `{absolute path}`, report what changed.
- `search`: grep for `{goal}`, reply `file:line` report, **no code changes**.
- `trace`: inspect `{symbol}` repository-wide; report definition, callers, and data flow with `file:line` evidence, **no file changes**.
- `test`: run the project's test suite, diagnose failures, **no file changes**.
- `lint`: run existing lint and format checks, diagnose failures, **no file changes**.
- `diagnose`: inspect pasted `{error}` text and relevant local code, report root cause and minimal fix direction, **no file changes**.
- `critique`: review `{file_or_diff}` for bugs, risks, security, and missing tests, **no file changes**.
- `check`: decide TRUE/FALSE for `{condition}`, must verify, answer a standalone YES/NO line.
- `until`: each iteration, "name ONE concrete next step, one line."; the round's
  `do()` then receives the full goal + that step (plus the previous gate's
  diagnostic on retries) — frozen in `_plan_step_prompt`/`_exec_prompt`.

All prompts travel after an option terminator (`--`), so task text can never
be parsed as CLI flags.

These templates are what the unit tests pin — changing a command's prompt
contract is a breaking change, visible in review.
