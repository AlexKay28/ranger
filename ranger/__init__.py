"""ranger — agent-as-a-library.

Run the opencode harness headlessly from plain Python code, for agentic-loop
prototyping. No chat, no interactivity: you write code, ranger runs the agent.

Live progress: every command prints a colored step line with a spinner and
elapsed clock (▶ … ⠹ 00:12 … ✓) straight to stderr, so returned strings stay
clean. Disable with Ranger(..., pretty=False) or per call (..., pretty=False).

    import ranger

    agent = ranger.Ranger(model="openrouter/anthropic/claude-sonnet-4.5")
    summary = agent.summarize("notes.md")
    path = agent.write("a one-page report on X")
    result = agent.do("rename all *.txt files in data/ to *.md")
    hits = agent.search("where do we parse config files?")
    ok = agent.check("all tests pass")     # bool: YES/NO verdict, never guessed
    green = agent.gate("python -m pytest -q")  # bool: pure exit-code gate

Discover available models and configure runs:

    print(ranger.Ranger.models(match="claude"))

    fast = ranger.Ranger(model="openrouter/google/gemini-2.5-flash")
    smart = ranger.Ranger(model="openrouter/anthropic/claude-sonnet-4.5")

    fast.search("todo items", title="quick scan")       # per-call override
    smart.do("refactor auth", timeout=1800)            # longer leash
    builder = smart.with_config(agent="build")          # configured copy
"""

from __future__ import annotations

# `subprocess`, `os` and `_Spinner` look import-only here — they ARE
# load-bearing seams: tests patch the package attributes
# `ranger.subprocess`, `ranger.os` and `ranger._Spinner`. `_Backend` is
# subclassed via `ranger._Backend`, `_ASYNC_TWIN_METHODS` is read via the
# package, and the names in __all__ are deliberate re-exports.
import os
import subprocess
from pathlib import Path

from ._util import (DEFAULT_MODEL, _LOG, _Spinner, _normalize_patterns,
                    RangerError, RangerTimeout, RangerHarnessError,
                    RangerCapacityError, is_infra_failure)
from ._contracts import _ASYNC_TWIN_METHODS, _MEMORY_BUDGET, _BOARD_BUDGET
from ._backends import (_Backend, _BACKEND_CLASSES, backends,
                        register_backend)
from ._board import Board
from ._debate import debate
from ._steps import Harness, Step
from ._runlog import verify_chain
from ._safety import SafetyMixin
from ._snapshots import SnapshotMixin
from ._loops import LoopsMixin
from ._multi import MultiMixin
from ._commands import CommandsMixin
from ._engine import EngineMixin

__all__ = ["Ranger", "RangerError", "RangerTimeout", "RangerHarnessError",
           "RangerCapacityError", "is_infra_failure", "DEFAULT_MODEL",
           "register_backend", "backends", "debate", "Board",
           "verify_chain", "Step", "Harness"]
__version__ = "0.15.0"

# One-time staleness warning guard: a process that resolves a run to the
# baked DEFAULT_MODEL is told once (per process) that the id may be stale.
# Lives ON THE PACKAGE: tests patch this attribute directly.
_DEFAULT_MODEL_WARNED = False


def _initial_model(model: "str | None", backend: str) -> "str | None":
    """Ctor model resolution: explicit beats RANGER_MODEL beats default."""
    if model:
        return model
    env_model = os.environ.get("RANGER_MODEL")
    if env_model:
        return env_model
    if backend == "opencode":
        _warn_default_model()
        return DEFAULT_MODEL
    return None


def _warn_default_model() -> None:
    """Warn once per process when the baked DEFAULT_MODEL is chosen.

    The package default is frozen at release time and can go stale; an
    explicit `model=` or `RANGER_MODEL` always silences this. Uses the
    module logger only — ranger never adds logging handlers.
    """
    global _DEFAULT_MODEL_WARNED
    if _DEFAULT_MODEL_WARNED:
        return
    _DEFAULT_MODEL_WARNED = True
    _LOG.warning(
        "ranger: using baked DEFAULT_MODEL '%s' which may be stale; "
        "pass model= or set RANGER_MODEL", DEFAULT_MODEL,
    )


class Ranger(SafetyMixin, SnapshotMixin, LoopsMixin, MultiMixin,
             CommandsMixin, EngineMixin):
    """A runnable coding agent backed by a headless harness CLI.

    Each method call spawns ONE headless harness run (`opencode run`
    by default; codex/pi/claude/openhands via `backend=`) in the
    working directory and returns the agent's final answer as a string.

    Args:
        model: opencode model ID in "provider/model" form; defaults to
            the RANGER_MODEL environment variable, then the package
            default (see `Ranger.models()`).
        cwd: working directory for the agent. `None` (default) inherits:
            the harness child runs in the Python process's CURRENT
            working directory (wherever it is at call time, with no
            `PWD` overlay); passing a path pins the agent to that
            directory for the instance's lifetime.
        timeout: seconds to wait for each run (default 10 min).
        auto: auto-approve tool permissions so the agent can actually
            read/write files without an interactive prompt.
        session: optional opencode session ID to continue across calls.
        agent: optional opencode agent name (e.g. "build", "plan", "general").
        title: optional session title for opencode runs.
        thinking: request thinking blocks in the model's output.
        pretty: live terminal progress (spinner, colors, clocks) on stderr
            while each command runs; off automatically when stderr is not a
            TTY or NO_COLOR is set.
        memory: record every command exchange to `self.context` (OpenAI
            message format) and recall recent context in later runs within
            a character budget. Manage with `context_summarize()` /
            `context_compact()` / `context_clear()`.
        skills: allow-list of skills/tools the agent may use for each
            run. Entries may be a path to a markdown/SKILL.md file
            (attached via opencode's --file flag), a directory (its
            SKILL.md and *.md files are attached), or a plain prose
            grant that is injected into the prompt as guidance.
        mode: opencode agent name to run as ("build", "plan", "general",
            or any custom agent defined in the project's opencode
            config). Legacy alias: `agent=`.
        effort: "low" | "medium" | "high" depth directive. "low" biases
            the prompt toward brevity; "high" forces thinking blocks and
            a verify-before-answering directive; "medium" is neutral.
        stats: request runs in JSON mode and record telemetry into
            `agent.last` (wall/model time, part count, answer size,
            opencode session id).
        backend: which harness to drive — "opencode" (default), "codex",
            "pi", "claude" or "openhands".
            The public API is identical; harness differences (CLI flags,
            sessions, stats schemas) are absorbed internally. See the
            Backends section of docs/API.md for the exact behavior map.
        retries: how many times to re-attempt a failed run when the
            failure is transport-class (`RangerTimeout` — the run
            exceeded its timeout, or `RangerHarnessError` — the CLI is
            missing or exited unexpectedly). Infra-classified failures
            (`ranger.is_infra_failure(exc)` — issue #72: capacity
            crashes `.capacity` from issue #60, ECONNRESET-class
            transport resets `.transport`, and `RangerTimeout`) sleep
            a fixed escalating backoff (2.0 → 8.0 → 30.0 s) before
            each respawn; every other failure respawns instantly.
            Prompt-contract failures (plain `RangerError`) never
            retry and raise immediately. Default 0.
        env: optional dict of environment variables merged over the fully
            inherited `os.environ` for the child CLI process (extend, never
            replace). `None` (default) means the child inherits everything
            except the harness's own session-identity variables —
            `OPENCODE_SESSION_ID` is ALWAYS stripped (issue #60: a child
            must never bind back to the orchestrator's session, and an
            explicit `env=` overlay cannot smuggle it back). See the
            "Child process environment" section of docs/API.md.
        allow: safety rail — list of path globs the agent may touch.
            `None`/empty (default) keeps today's behavior; non-empty
            restricts mutating commands to matching paths (fully
            replaceable per call via `allow=[...]`). Pure-Python
            predicates, never prompt instructions (paradigm law 4).
        deny: safety rail — path globs the agent may NEVER touch.
            Checked BEFORE `allow` (deny always wins), for every target
            the caller names (edit/write) and every path a do() actually
            changed (verified post-run via git when rails are active).
        snapshots: opt in to best-effort git snapshots before mutating
            commands (`do`, `edit`, `write`): tracked+untracked-but-not-
            ignored state is committed to a hidden ref
            `refs/ranger/snapshots/<tag>` using a TEMPORARY index — the
            real index and working tree are never touched. Restore with
            `agent.rollback()`. Snapshots are logged, never claimed when
            absent (non-git cwd → skipped, `RangerError` only on explicit
            `snapshot()`/`rollback()` calls). Default off so the per-call
            subprocess accounting stays exact.

    Every command method also accepts any of the per-run settings above
    as a keyword override for that single call, e.g.
    `agent.do(goal, model=..., timeout=...)` — except `cwd` and
    `snapshots`: `cwd` is agent identity (constructor/`with_config`
    only), `snapshots` is constructor-level policy (no per-call
    override, no `with_config` key).
    """

    #: per-run default for the opt-in skill-file excerpt cap (chars):
    #: None = whole files. Set per call (`ask(..., skills_budget=N)`) or
    #: keep a policy with `with_config(skills_budget=N)`. Applies where
    #: backends INLINE skills (codex/claude/openhands); native
    #: file-attachment backends send full files — unaffected.
    skills_budget = None

    #: per-run default for the opt-in check() evidence return: None = off
    #: (check() keeps returning a bare bool). Set per call
    #: (`check(..., evidence=True)`) or keep a policy with
    #: `with_config(evidence=True)`. Meaningful only for check() and its
    #: async twin — inert everywhere else.
    evidence = None

    #: per-run default for the opt-in child-env deny rail: None = no
    #: USER rail — the child keeps inheriting everything the default
    #: session-identity strip allows (issue #60 always removes
    #: SESSION_ENV_STRIP — currently just OPENCODE_SESSION_ID — no
    #: opt-out). Set per call (`ask(..., env_deny=["AWS_SECRET_ACCESS_KEY"])`),
    #: keep a policy with `with_config(env_deny=[...])`, or assign the
    #: attribute directly — no ctor keyword exists because the ctor
    #: sits at its 22-parameter budget, the same trade skills_budget
    #: and evidence made. Denied NAMES are stripped AFTER the env=
    #: overlay is applied, so an explicit env={"NAME": ...} cannot
    #: bypass the rail.
    env_deny = None

    #: per-run default for the opt-in run audit log: None = off, zero
    #: behavior change and zero filesystem effects. Set the JSONL path
    #: per call (`agent.do(goal, run_log="session.jsonl")`), keep a
    #: policy with `with_config(run_log=...)`, or assign the attribute.
    #: Every COMPLETED run (sync and async twins — so every loop round
    #: too) and every completed gate() evaluation then appends ONE
    #: honest record: timestamp, label, backend+model, a prompt DIGEST
    #: (char count + SHA-256 prefix — never the text), the last gate
    #: verdict when one exists, and the per-run costs delta; an errored
    #: run names its exception class instead. No ctor keyword exists
    #: (the ctor sits at its 22-parameter budget, the same trade
    #: skills_budget/evidence/env_deny made).
    run_log = None

    #: per-run default for the opt-in LEAN child environment (issue #61):
    #: False (default) keeps the full-inherit contract above; True rebuilds
    #: the harness child's env from the FROZEN curated allowlist
    #: (ranger._util._LEAN_ENV_KEYS plus the LC_* locale family) instead of
    #: os.environ — removing the inherited-config fleet multiplier
    #: wholesale (one inherited OPENCODE_*/MCP/plugin var boots ~10
    #: processes per child). Explicit env= overlays still merge OVER the
    #: curated base (that is the supported channel for a needed extra
    #: var, e.g. env={"OPENCODE_CONFIG": ...}), env_deny still strips
    #: last, and the always-on SESSION_ENV_STRIP still strips last-of-all.
    #: Set per call (`ask(..., lean_env=True)`), keep a policy with
    #: `with_config(lean_env=True)`, or assign the attribute directly —
    #: no ctor keyword exists (the ctor sits at its 22-parameter budget,
    #: the same trade skills_budget/evidence/env_deny/run_log made).
    #: Applies to the harness child runs (sync and async twins); gate()
    #: and ranger's own git plumbing keep today's env, like env_deny.
    #: The default-flip candidate: current default inherits
    #: everything; the flip is deferred past 0.11.0 per issue #61
    #: (operator decision, 2026-12-01).
    lean_env = False

    #: per-run default for the opt-in per-child resource caps (issue
    #: #62): None (default) = off, byte-identical spawns today. A dict
    #: of {name: positive int} arms the harness child with its OWN
    #: rlimits via a `prlimit --as=... --cpu=... --nproc=... --nofile=...`
    #: argv wrapper (util-linux prlimit(1); the sync and async twins
    #: spawn the same prefixed argv): `as_mb` (RLIMIT_AS in MiB — a
    #: runaway allocator dies at ITS limit instead of tripping the
    #: fleet's shared memcg), `cpu_s` (RLIMIT_CPU in seconds — a CPU
    #: spin becomes a loud SIGXCPU instead of burning the slot),
    #: `nproc` (RLIMIT_NPROC — caps fork storms; Linux counts
    #: PER-USER, so a whole fleet under one uid shares the count),
    #: `nofile` (RLIMIT_NOFILE — caps fd leaks). Limits apply to the
    #: direct child and are inherited by exec'd descendants. A child
    #: that dies at its cap classifies as capacity (`RangerHarnessError
    #: .capacity`; under a cap SIGKILL -9 and SIGXCPU -24 map too), so
    #: its retries pace like the memcg crash it replaces — never
    #: laundered as a model failure. Validated at the shared options
    #: seam (unknown keys / bad values refuse early, before any spawn).
    #: Set per call (`ask(..., child_limits={"as_mb": 1024})`), keep a
    #: policy with `with_config(child_limits=...)`, or assign the
    #: attribute — no ctor keyword (the 22-parameter budget, the same
    #: trade skills_budget/evidence/env_deny/run_log/lean_env made).
    #: Applies to harness child runs (sync and async twins); gate()
    #: and ranger's own git plumbing keep today's behavior.
    child_limits = None

    #: per-run default for the opt-in pre-spawn capacity sensing (issue
    #: #63): None (default) = off, byte-identical today — no cgroup read
    #: ever happens. A dict like {"memory_pct": 90.0, "pids_pct": 90.0}
    #: arms the ONE pre-spawn check both transports share (the prep
    #: seam, so sync and async twins — and every loop round): before
    #: any child is launched, ranger reads the process's OWN cgroup v2
    #: usage/limit (memory.current/max, pids.current/max via
    #: /proc/self/cgroup + the /sys/fs/cgroup mount) and REFUSES the
    #: run with `RangerCapacityError` when usage already exceeds the
    #: threshold percentage of the limit — the message carries the
    #: measured numbers plus a sizing suggestion, instead of launching
    #: doomed children to learn the ceiling. Honest negatives are
    #: documented no-ops that PROCEED, never a fabricated verdict and
    #: never a failed run: cgroup v1 hosts, hidden/unreadable cgroup
    #: or proc files, and "max" (no limit configured — nothing to
    #: refuse against). The refusal is a distinct pre-spawn failure:
    #: NOT `RangerHarnessError.capacity` (post-run crash
    #: classification) and never retried — a retry would burn budget
    #: into a wall the check can already measure. Validated at the
    #: shared options seam (unknown keys / values outside (0, 100]
    #: refuse early, before any snapshot or spawn). Set per call
    #: (`ask(..., capacity_check={"memory_pct": 90})`), keep a policy
    #: with `with_config(capacity_check=...)`, or assign the attribute
    #: — no ctor keyword (the parameter budget, the same trade
    #: skills_budget/evidence/env_deny/run_log/lean_env/child_limits
    #: made). Composes with leak-free fleet policy: `lean_env` makes
    #: each child cheap, `child_limits` caps one runaway, and this
    #: policy refuses to launch into a box that is ALREADY measured
    #: full. Size the fleet with examples/code-work/fleet_sizing.py.
    capacity_check = None

    #: per-run default for the opt-in shared board (issue #68): None
    #: (default) = off, byte-identical compositions today — no board
    #: object exists, nothing is ever posted or read. A ranger.Board
    #: (usually via `board.attach(agent, name=...)`, sugar for
    #: `with_config(board=board, board_name=name)`) turns on BOTH
    #: seams: every COMPLETED ask/do/edit/write appends one
    #: `{name, ts, label, text}` row at the run-completion seam
    #: (errored/interrupted runs and pure fact labels never post), and
    #: every dialogue composition prepends the latest rows as a
    #: NOT-verified read-back block (pure labels never read it — a
    #: verdict must not be a function of peer chat). No ctor keyword
    #: exists (the 22-parameter budget, the same trade the other
    #: policy knobs made); keep a policy with `with_config(board=...)`
    #: or assign the attribute. NOT a fact store, NOT durable, and
    #: the only thing `attach()` shares — the clone's context/_costs
    #: stay its own (issue #21).
    board = None

    #: the agent's name on its board (issue #68): set by
    #: `board.attach()` on the clone; callers may pass it manually too
    #: (`with_config(board=b, board_name="ci")`). Validated at the
    #: shared options seam: a non-empty str whenever `board` is set, or
    #: None when no board is set (a name without a board refuses).
    board_name = None

    #: per-run default for the opt-in idempotent replay guard for
    #: effectful commands (issue #74): False (default) = off,
    #: byte-identical retries today. True requires a `run_log` policy
    #: (or per-call run_log=...) to do anything — the run_log IS the
    #: store, and without it the guard is HONESTLY INERT (documented,
    #: no sidecar file): a retried write/edit/transform keeps today's
    #: at-least-once behavior. Armed and with a run_log active, each
    #: retried `edit`/`write` run (transform() fans out onto per-file
    #: edit()s) appends one "retry" attempt record carrying
    #: envelope/before/after content digests, and the replay hook —
    #: one seam, shared by the sync and async ladders — decides
    #: BEFORE the re-spawn: work already landed → the re-spawn is
    #: skipped with an honest "[ranger already-applied]" result;
    #: target externally changed mid-retry → a LOUD RangerError
    #: refusing the double-apply, never a silent re-edit; no evidence
    #: → today's behavior. `do()` names no single target: retried
    #: do()s are documented-unprotected (records carry honest
    #: absence markers). Validated at the shared options seam (a
    #: non-bool refuses early, before any snapshot or spawn). Set per
    #: call (`agent.edit(f, instr, idempotent_effectful=True)`), keep
    #: a policy with `with_config(idempotent_effectful=True)`, or
    #: assign the attribute — no ctor keyword exists (the ctor sits
    #: at its 22-parameter budget, the same trade the other policy
    #: knobs made). See "Idempotent effectful retries" in docs/API.md.
    idempotent_effectful = False

    #: per-run default for the board read-back block's char budget
    #: (issue #68): latest-first rows within this many characters,
    #: oldest dropped whole — the same bounded-recall philosophy as
    #: `memory_budget`. Validated at the shared options seam like
    #: `skills_budget` (a positive int); the default comes from
    #: `_contracts._BOARD_BUDGET` (4000).
    board_budget = _BOARD_BUDGET

    def __init__(
        self,
        model: str | None = None,
        cwd: str | Path | None = None,
        timeout: float = 600.0,
        auto: bool = True,
        session: str | None = None,
        agent: str | None = None,
        title: str | None = None,
        thinking: bool = False,
        pretty: bool = True,
        memory: bool = True,
        memory_budget: int = _MEMORY_BUDGET,
        skills: "list | None" = None,
        mode: str | None = None,
        effort: str = "medium",
        stats: bool = False,
        backend: str = "opencode",
        retries: int = 0,
        env: dict | None = None,
        allow: "list[str] | None" = None,
        deny: "list[str] | None" = None,
        snapshots: bool = False,
    ) -> None:
        if effort not in ("low", "medium", "high"):
            raise ValueError(f"effort must be low|medium|high, got {effort!r}")
        if backend not in _BACKEND_CLASSES:
            raise ValueError(
                f"backend must be one of {', '.join(sorted(_BACKEND_CLASSES))}, "
                f"got {backend!r}"
            )
        self.backend = backend
        # raw explicit choice; effective default is resolved per run so a
        # per-call backend switch never inherits the other backend's default
        self._model_explicit = model
        # ctor-site default resolution: kept for its once-per-process
        # staleness warning — the live value is the `model` property below
        _initial_model(model, backend)
        self.cwd = str(Path(cwd).resolve()) if cwd else None
        self.timeout = timeout
        self.auto = auto
        self.session = session
        self.agent = agent
        self.mode = mode
        self.title = title
        self.thinking = thinking
        self.pretty = pretty
        self.memory = memory
        self.memory_budget = memory_budget
        self.skills = skills
        self.effort = effort
        self.stats = stats
        self.retries = retries
        self.env = env
        self.last: dict = {}
        #: OpenAI-format conversation state: {"role", "content"} dicts.
        self.context: list[dict] = []
        #: opt-in: snapshot via git before mutating commands (do/edit/write)
        self.snapshots = snapshots
        #: safety rails (issue #3): path globs the agent may / may never
        #: touch — pure-Python predicates, never prompt politeness
        self.allow = _normalize_patterns("allow", allow)
        self.deny = _normalize_patterns("deny", deny)
        self.dry_run = False   # per-call switch only (see _RUN_KEYS)
        #: explicit Python-side snapshot registry: {"tag", "sha", "time"}
        self.snapshot_log: list[dict] = []
        self._snap_seq = 0
        #: rails-serialization state for do_async (issue #46):
        #: {"loop": <running loop>, "lock": <asyncio.Lock>} — mutated
        #: lazily by `_do_rails_lock`, SHARED by `with_config()` clones
        #: (a configured variant is the same agent for rails purposes)
        self._rails_state: dict = {"loop": None, "lock": None}
        #: cumulative cost/telemetry ledger (issue #6) — always recorded;
        #: tokens_* stay None until a backend actually reports them
        self._costs: dict = {
            "calls": 0, "chars_in": 0, "chars_out": 0,
            "tokens_in": None, "tokens_out": None, "wall_s": 0.0,
        }

    @property
    def model(self) -> "str | None":
        """Model the next run resolves to (never lies about fallbacks).

        Assignment is the explicit ctor choice (issue #22): setting
        `agent.model = "x"` behaves exactly like `Ranger(model="x")` —
        explicit, so it wins over `RANGER_MODEL` and the backend default
        and drives the `--model` the next spawned run passes.
        """
        return _initial_model(self._model_explicit, self.backend)

    @model.setter
    def model(self, value: "str | None") -> None:
        self._model_explicit = value

    def __repr__(self) -> str:
        """Return a compact description of the core run settings."""
        parts = (f"model={self.model!r}", f"backend={self.backend!r}",
                 f"memory={self.memory!r}", f"cwd={self.cwd!r}")
        return f"Ranger({', '.join(parts)})"
