"""The transport engine: run-option resolution, prompt composition, spawn/kill/complete pipelines for BOTH seams (sync Popen transport, asyncio), the costs ledger."""
from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from ._util import (DEFAULT_MODEL, _LOG, _c, _clip, _kill_tree,
                    _RUN_KEYS, _normalize_env_names, RangerError,
                    RangerTimeout, RangerHarnessError, RangerCapacityError,
                    UI_NOTE_CLIP,
                    UI_RETRY_CLIP, RECALL_MSG_OVERHEAD, KILL_WAIT_S,
                    SECONDS_PER_MIN, RUN_NOTE_CLIP,
                    SESSION_ENV_STRIP, CAPACITY_STDERR_MARKERS,
                    CAPACITY_BACKOFF_S,
                    SIGABRT_RC, TRANSPORT_STDERR_MARKERS,
                    is_infra_failure,
                    _LEAN_ENV_KEYS, _LEAN_ENV_PREFIXES,
                    _CHILD_LIMITS_SPECS, PRLIMIT_BIN, CAP_LIMIT_RCS)
from ._runlog import (append_run_log, append_run_log_best_effort,
                      costs_delta, digest_prefix, utc_now_iso)
from ._contracts import _PURE_LABELS
# issue #68: the shared board — its class (the seam's type check),
# its read-side render and its write-side completion hook, one source
from ._board import Board, board_block, post_completed_run
# issue #63: the pre-spawn cgroup sensing gate + its threshold-spec
# dict (the validator pins known keys against it) live in _capacity
from ._capacity import _capacity_gate, _CAPACITY_FILE_SPECS
# issue #68: the shared board's policy validators live in its own
# module (the _capacity.py pattern) — engine calls them at the seam
from ._board import board_block, post_completed_run, \
    validate_board, validate_board_budget

# direct binding, deliberately NOT subprocess.Popen: the sync transport
# and gate() keep separate patch seams, so a test faking one never
# swallows calls meant for the other
from subprocess import Popen as _Popen  # noqa: E402 (seam comment above)


def _warn_default_model():
    """Mock seam forwarder: the patchable guard lives on the package."""
    import ranger
    ranger._warn_default_model()


def _session_vars_to_strip() -> "list[str]":
    """Harness-identity names the parent env actually carries (#60)."""
    return [var for var in SESSION_ENV_STRIP if var in os.environ]


def _apply_env_rails(child: dict, strip: "list[str]",
                     deny: "list[str] | None") -> None:
    """Strip the env rails off a finished child env, in place.

    The ONE rail-application seam for both modes (law 5): the
    always-on session-identity strip (#60) composes with the user
    env_deny rail, and each applies AFTER the overlay — a rail an
    overlay can bypass is not a rail.
    """
    for var in strip + list(deny or ()):
        child.pop(var, None)


def _lean_base_env() -> dict:
    """The curated lean base (issue #61) pulled from ``os.environ``.

    Every exact name in ``_LEAN_ENV_KEYS`` plus the WHOLE ``LC_*``
    locale family (prefix semantics, documented in ``_LEAN_ENV_KEYS``)
    that the parent env actually carries — the vars a CLI harness
    needs to RUN, nothing it merely likes. Inheritance of everything
    else is the caller's explicit ``env=`` business, never a guess.
    """
    base = {k: os.environ[k] for k in _LEAN_ENV_KEYS if k in os.environ}
    base.update({k: v for k, v in os.environ.items()
                 if k.startswith(_LEAN_ENV_PREFIXES)})
    return base


def _lean_child_env(cwd, overlay, deny, strip) -> dict:
    """The LEAN-mode child env (issue #61) — composition, one place.

    Inheritance of ``os.environ`` is BYPASSED entirely; the exact
    documented order is: (1) curated base (``_lean_base_env()`` — the
    vars a CLI harness needs to RUN; everything else the parent
    carries is deliberately dropped), (2) ``PWD=cwd`` when pinned,
    (3) the ``env`` overlay(s) merging OVER the base (the explicit
    opt-in channel: an ``env={"OPENCODE_CONFIG": ...}`` SURVIVES while
    an inherited OPENCODE_*/MCP/plugin var is gone), (4) ``deny``
    (the env_deny rail) removing names, (5) the always-on
    SESSION_ENV_STRIP removing harness-identity names LAST-of-all
    (issue #60 — an explicit overlay cannot smuggle the
    orchestrator's session back). A lean child that needs a missing
    var fails as today's honest ``RangerHarnessError`` with the CLI's
    own stderr — never a silent guess, never a var added behind the
    caller's back, NEVER a magic fallback to full inheritance; the
    supported fix is an explicit ``env={"NEEDED": ...}``, not a wider
    frozen list. See "Child process environment" in docs/API.md for
    the contract and the fleet recipe.
    """
    child = _lean_base_env()          # os.environ inheritance is
    if cwd is not None:               # BYPASSED in lean mode
        child["PWD"] = cwd
    child.update(overlay)
    _apply_env_rails(child, strip, deny)
    return child


def _run_failed(backend: str, returncode: int, stderr: str,
                capped: bool = False) -> RangerHarnessError:
    """Build the run-failed RangerHarnessError, classifying capacity.

    The ONE factory both transports raise through (law 5: shape at the
    shared seam, never a fork). Message unchanged: "<backend> run
    failed (exit N):" plus the stripped stderr. Classification is a
    machine-checkable attribute, not a subclass: ``capacity=True``
    marks ENVIRONMENT pressure — a SIGABRT returncode (-6, the
    Bun/JSC failed-allocation abort) or a stderr that names thread or
    resource exhaustion (case-insensitive: "Failed to start HTTP
    Client thread", "EAGAIN") — so the retry loop can pace respawns
    instead of slamming the same wall. Ordinary stderr is never
    classified: a bad model id that happens to print those letters in
    a sentence is not a capacity signature.

    ``capped`` (issue #62): True only when an explicit child_limits
    policy armed THIS run's per-child rlimits. Under a cap, the
    cap's own kill signatures — SIGKILL (-9) and SIGXCPU (-24, the
    RLIMIT_CPU soft-limit kill) — classify capacity too, so a child
    that died at ITS limit paces like the memcg crash it replaced
    and never launders as a model failure. Without a cap policy the
    two returncodes keep today's unclassified shape: -9 is more
    often a kernel OOM-kill or an operator kill than the child's
    own limit.

    Issue #72: provider-side connection resets (the frozen
    ``TRANSPORT_STDERR_MARKERS``) set the distinct ``transport`` flag.
    """
    exc = RangerHarnessError(
        f"{backend} run failed (exit {returncode}):\n{stderr.strip()}"
    )
    lowered = stderr.lower()
    if returncode == SIGABRT_RC or any(
            marker in lowered for marker in CAPACITY_STDERR_MARKERS):
        exc.capacity = True
    elif capped and returncode in CAP_LIMIT_RCS:
        exc.capacity = True
    if any(marker in lowered for marker in TRANSPORT_STDERR_MARKERS):
        exc.transport = True
    return exc


def _backoff_s(exc: BaseException, attempt: int) -> float:
    """Seconds to sleep before respawn attempt N (1-based) — pure.

    Issue #72 widened this seam from capacity-only to EVERY infra
    failure ``is_infra_failure()`` classifies — capacity-class crashes
    (``exc.capacity``, issue #60), transport-reset signatures
    (``exc.transport``, issue #72) and ``RangerTimeout`` (a timeout is
    transient pressure too, never a content verdict) — because the
    issue's field evidence showed provider resets and timeouts are the
    SAME wall-slamming pressure memcg aborts are: per-attempt pacing
    is required before declaring the attempt dead. ALL of them pace
    on the SAME escalating schedule ``CAPACITY_BACKOFF_S``, verbatim:
    retry 1 waits 2.0s, retry 2 waits 8.0s, retry 3 and every later
    one wait 30.0s — the #60 capacity schedule is UNCHANGED (same
    name, same milestones) and the widened classes share it: one seam,
    one schedule (law 1), and no field evidence justifies a sibling
    tuple. ``RangerCapacityError`` never reaches here: the pre-spawn
    refusal (issue #63) is not caught by the retry loops, so it stays
    an honest un-retried failure even though the predicate classifies
    it infra. EVERY other transport failure keeps today's instant
    respawn — backoff applies to infra signatures only, and there is
    deliberately no ``backoff=`` option: the schedule is fixed,
    documented behavior (no signature change; issue #60 already
    declined the option). Law 3: backoff PACES retries, it never
    swallows exhaustion; the final failure after retries is the same
    honest error either way.
    """
    if not is_infra_failure(exc):
        return 0.0
    return CAPACITY_BACKOFF_S[min(attempt - 1, len(CAPACITY_BACKOFF_S) - 1)]


def _capacity_pause(exc: BaseException, attempt: int) -> None:
    """Sleep the infra backoff before a SYNC respawn (or nothing).

    The transport retry loops call this unconditionally: a non-infra
    failure backs off 0.0s — today's instant respawn.
    """
    pause = _backoff_s(exc, attempt)
    if pause:
        _LOG.info("infra backoff %.0fs before retry attempt %d",
                  pause, attempt)
        time.sleep(pause)


async def _capacity_pause_async(exc: BaseException, attempt: int) -> None:
    """Await the same fixed backoff schedule on the ASYNC twin.

    One seam, one schedule (law 1): the async transport paces exactly
    like the sync one — a separate helper only because the sleep is.
    """
    pause = _backoff_s(exc, attempt)
    if pause:
        _LOG.info("infra backoff %.0fs before retry attempt %d",
                  pause, attempt)
        await asyncio.sleep(pause)


def _child_limits_argv(limits: dict) -> "list[str]":
    """The prlimit(1) argv prefix arming one child's rlimits (issue #62).

    Mechanism choice, defended ONCE here: a tiny EXEC WRAPPER — the
    resolved argv is prefixed `prlimit --as=... --cpu=... <cmd>` — NOT
    ``preexec_fn`` with ``resource.setrlimit``. The direct path is
    documented thread-unsafe (a ``preexec_fn`` callback can deadlock
    when the spawning Python process has other threads, and the asyncio
    transport runs inside an event-loop thread with the very threads
    preexec warns about), so it cannot honestly serve BOTH transports.
    The wrapper serves both with one shape: prep builds the prefix once
    (law 5 — sync and async spawn the SAME argv, byte-identical by
    construction), prlimit execs the real CLI after setting soft AND
    hard rlimits, and the limits apply to the direct child and are
    inherited by every exec'd descendant.

    Honest kernel semantics (also pinned in docs/API.md):
    - a child exceeding RLIMIT_AS typically dies on a failed
      allocation (JS aborts → SIGABRT rc -6, already capacity since
      issue #60) or is killed (SIGKILL rc -9);
    - RLIMIT_CPU kills with SIGXCPU (rc -24) at the soft limit;
    - RLIMIT_NPROC on Linux is PER-USER: the cap counts processes of
      the child's real uid, so a cap may refuse the child's OWN fork
      attempts while other-user processes are unaffected — and a
      whole fleet under one uid SHARES the count;
    - RLIMIT_NOFILE surfaces as EMFILE errors, not a signal.

    Pure: ``limits`` already validated (positive ints, known keys)
    at the options seam; the argv is deterministic (alphabetical key
    order, kernel units via ``_CHILD_LIMITS_SPECS``).
    """
    argv = [PRLIMIT_BIN]
    for key in sorted(limits):
        flag, scale = _CHILD_LIMITS_SPECS[key]
        argv.append(f"{flag}{limits[key] * scale}")
    return argv


def _capped_argv(limits: "dict | None", cmd: list) -> list:
    """Linear argv under a child_limits policy (issue #62), or cmd.

    The ONE cap-application seam both transports inherit (they spawn
    prep["cmd"], so one helper equips both): no policy → the argv
    UNCHANGED, byte-identical today; a policy → the prlimit wrapper
    must exist (`shutil.which`), else the run refuses HERE with an
    honest RangerError before any spawn — per the contract, never at
    child-run time (law 5: validation at the seam, and a plain
    RangerError never re-attempts through the retry loop).
    """
    if not limits:
        return cmd
    if shutil.which(PRLIMIT_BIN) is None:
        raise RangerError(
            f"{PRLIMIT_BIN}(1) not found on PATH — child_limits needs the "
            "util-linux prlimit wrapper (install util-linux or drop the "
            "policy)"
        )
    return _child_limits_argv(limits) + cmd


from ._backends import _BACKEND_CLASSES  # noqa: E402 (runs reference it)


def _spinner_cls():
    """Resolve _Spinner through the package at CALL time.

    Tests patch the package attribute ``ranger._Spinner`` — baking the
    class into this module would hide the attribute the mock seam targets.
    """
    import ranger
    return ranger._Spinner


def _popen_run(cmd, cwd, env, timeout):
    """The sync transport seam: one contained Popen spawn + communicate.

    Spawns ``cmd`` in its own session with pipes and waits up to
    ``timeout`` seconds, then returns the Popen proc with ``.stdout``/
    ``.stderr``/``.returncode`` filled in — the same fields callers read
    off run()'s CompletedProcess. On timeout or KeyboardInterrupt it
    kills the child's WHOLE session via ``_kill_tree`` (the exact
    mechanism gate() uses) and re-raises, so the harness's own
    grandchildren cannot survive a contained blast — plain
    `subprocess.run` only ever kills the direct child.
    """
    proc = _Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=True,  # own pg → contained blast
    )
    try:
        proc.stdout, proc.stderr = proc.communicate(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        # kill the whole NEW SESSION (CLI plus every tool it spawned),
        # then re-raise so the original exit path stays untouched —
        # the same KeyboardInterrupt semantics as gate()
        _kill_tree(proc)
        raise
    return proc


class EngineMixin:
    """Mixin — composed into ranger.Ranger (no bases)."""

    def _child_env(self, env: "dict | None" = None,
                   deny: "list[str] | None" = None,
                   lean=None) -> "dict | None":
        """Environment for child CLI processes.

        Full inherited ``os.environ`` (including secrets) extended with
        ``PWD=agent.cwd`` and the ``env`` overlay(s). A per-call ``env``
        merges OVER the per-instance ``env`` (same-key wins, unrelated
        keys survive) — it extends, never replaces. LEAN MODE (issue
        #61, ``lean_env`` truthy): inheritance is BYPASSED —
        ``_lean_child_env`` builds the curated child env instead.

        SESSION-IDENTITY STRIP (issue #60, default ON): the harness's
        own session identity vars (``SESSION_ENV_STRIP`` — currently
        just ``OPENCODE_SESSION_ID``) are ALWAYS removed, exactly like
        the env_deny rail — AFTER the overlay, so an explicit
        ``env={"OPENCODE_SESSION_ID": ...}`` cannot smuggle the
        orchestrator's session into the child, and with NO opt-out
        (the supported forwarding channel is the explicit `session=`
        run option). The ONLY deviation from byte-identical ``None``
        inheritance; everything else passes through untouched.

        ``deny`` (the env_deny rail) REMOVES the named variables AFTER
        the overlay — a rail an overlay can bypass is not a rail.
        Rationale and fleet recipes: "Child process environment" in
        docs/API.md.
        """
        overlay: dict = {**(self.env or {}), **(env or {})}
        strip = _session_vars_to_strip()
        if lean:
            return _lean_child_env(self.cwd, overlay, deny, strip)
        if self.cwd is None and not (overlay or deny or strip):
            return None
        child = dict(os.environ)
        if self.cwd is not None:
            child["PWD"] = self.cwd
        child.update(overlay)          # extends, never replaces
        # BOTH rails apply AFTER the overlay: the default session-identity
        # strip composes with env_deny, and neither can be smuggled past
        _apply_env_rails(child, strip, deny)
        return child

    def _env_from_o(self, o: dict) -> "dict | None":
        """Child env for one resolved options dict `o` — the ONE call
        both spawn sites share (sync and async twins, law 1), so the
        harness-children env contract (env overlay, env_deny rail,
        lean mode + session strip) can never fork between transports.
        """
        return self._child_env(o.get("env"), o.get("env_deny"),
                               o.get("lean_env"))

    @property
    def costs(self) -> dict:
        """Cumulative cost/telemetry ledger across ALL completed calls.

        Law-4 state: explicit, Python-side, always recorded —
        `stats=True` is NOT required (it only switches the harness run
        into JSON mode for `last`; the ledger feeds on whatever
        telemetry any run happens to produce, plus prompt/answer sizes
        and wall time, which need no harness cooperation).

            {"calls": int,          # completed agent runs
             "chars_in": int,       # prompt characters sent, total
             "chars_out": int,      # answer characters received, total
             "tokens_in": None|int, # None until a backend reports tokens
             "tokens_out": None|int,
             "wall_s": float}       # summed subprocess wall time

        Per agent: a `debate`/`refine_with` partner keeps its own
        ledger — inspect each agent's `costs` separately. Reset (and
        collect) with `costs_reset()`. The returned dict is a copy;
        mutating it never touches the ledger.
        """
        return dict(self._costs)

    def costs_reset(self) -> dict:
        """Return the current ledger and zero it (bounded accounting).

        The classic "what did this loop cost?" idiom:

            agent.costs_reset()
            result = agent.until("make tests green", gate_cmd=...)
            print(result["iterations"], agent.costs)   # this loop only

        Failed and interrupted runs never record — `calls` counts
        completed agent runs only.
        """
        ledger = dict(self._costs)
        self._costs = {
            "calls": 0, "chars_in": 0, "chars_out": 0,
            "tokens_in": None, "tokens_out": None, "wall_s": 0.0,
        }
        return ledger

    def _record_costs(self, chars_in: int, chars_out: int,
                      info: dict | None, wall_s: float) -> None:
        """Merge one completed run into the ledger. Never raises."""
        c = self._costs
        c["calls"] += 1
        c["chars_in"] += chars_in
        c["chars_out"] += chars_out
        c["wall_s"] = round(c["wall_s"] + max(wall_s, 0.0), 2)
        if info:
            ti, to = info.get("input_tokens"), info.get("output_tokens")
            if ti is not None:
                c["tokens_in"] = (c["tokens_in"] or 0) + int(ti)
            if to is not None:
                c["tokens_out"] = (c["tokens_out"] or 0) + int(to)

    @staticmethod
    def _merged_run_options(base: dict, ov: dict) -> dict:
        """Ctor snapshot merged with known per-call keys. Pure, no raises."""
        opts = dict(base)
        opts.update({k: v for k, v in ov.items() if k in _RUN_KEYS})
        return opts

    def _run_record(self, prep: dict, status: str,
                    error: "str | None" = None) -> "dict | None":
        """One honest audit record for an agent run; None when off.

        The record digests the rendered prompt (char count + SHA-256
        prefix — never the text), names the backend/model and carries
        the per-run costs delta; `last_gate` rides along when a gate
        verdict exists at record time (loop rounds), and an error run
        names its exception class instead of guessing a status.
        """
        if prep["o"].get("run_log") is None:
            return None
        record = {
            "ts": utc_now_iso(),
            "label": prep["label"],
            "backend": prep["backend"],
            "model": prep["o"]["model"],
            "prompt_chars": len(prep["full_prompt"]),
            "prompt_sha": digest_prefix(prep["full_prompt"]),
            "status": status,
            "costs_delta": costs_delta(prep["costs_before"], self._costs),
        }
        if error is not None:
            record["error"] = error
        gate_ev = getattr(self, "_gate_last", None)
        if gate_ev is not None:
            record["last_gate"] = {"ok": gate_ev[0], "output": gate_ev[1]}
        return record

    def _run_log_ok(self, prep: dict) -> None:
        """append_run_log for a COMPLETED run — refusals propagate.

        A run_log whose parent directory is missing fails the run
        here (law 5): the append is the completion seam itself, so a
        refused record means a refused run — never a silent skip.
        """
        record = self._run_record(prep, "ok")
        if record is not None:
            append_run_log(prep["o"]["run_log"], record)

    def _run_log_error(self, prep: dict, exc: BaseException) -> None:
        """Best-effort error record for a refused/errored run.

        The original exception keeps traveling untouched: a broken
        run_log must never mask why the run actually failed.
        """
        record = self._run_record(prep, "error", type(exc).__name__)
        if record is not None:
            append_run_log_best_effort(prep["o"]["run_log"], record)

    @staticmethod
    def _effective_agent_mode(opts: dict, ov: dict):
        """Per-call agent/mode beats ctor mode beats ctor agent (law 4)."""
        per_call_agent = ov.get("agent") or ov.get("mode")
        ctor_agent = opts.get("mode") or opts.get("agent")
        return per_call_agent or ctor_agent

    @staticmethod
    def _validate_skills_budget(skills_budget) -> None:
        """skills_budget: None (off) or a positive int — refuse the rest."""
        if skills_budget is None:
            return
        if (not isinstance(skills_budget, int) or isinstance(skills_budget, bool)
                or skills_budget < 1):
            raise ValueError(
                f"skills_budget must be a positive int, got {skills_budget!r}")

    @staticmethod
    def _validate_evidence(evidence) -> None:
        """evidence: None (off) or a bool — refuse the rest."""
        if evidence is None:
            return
        if not isinstance(evidence, bool):
            raise ValueError(
                f"evidence must be a bool, got {evidence!r}")

    @staticmethod
    def _validate_lean_env(lean_env) -> None:
        """lean_env: None (off, like evidence) or a bool — refuse the rest.

        Same shape as `_validate_evidence` (the established bool-policy
        pattern): the value validates at the shared options seam, so
        per-call, with_config policy and the class default all flow
        through ONE check — a truthy string like lean_env="yes" is
        refused early, never silently coerced to True.
        """
        if lean_env is None:
            return
        if not isinstance(lean_env, bool):
            raise ValueError(
                f"lean_env must be a bool, got {lean_env!r}")

    @staticmethod
    def _validate_child_limits(child_limits) -> None:
        """child_limits: None (off) or a dict of {name: positive int}.

        The issue-#62 per-child resource rails. Same seam discipline as
        `_validate_lean_env` (the established policy pattern): the
        value validates at the shared options seam, so per-call,
        with_config policy and the class default all flow through ONE
        check — a malformed policy refuses BEFORE any snapshot or
        spawn, NEVER at child-run time. Known names are pinned in
        ``_CHILD_LIMITS_SPECS`` (as_mb / cpu_s / nproc / nofile — each
        defensible in one clause, see its comment); a non-dict, an
        empty dict, an unknown key or a non-positive-int value is
        refused with the offending piece quoted.
        """
        if child_limits is None:
            return
        if not isinstance(child_limits, dict):
            raise ValueError(
                f"child_limits must be a dict of {{name: limit}}, got a "
                f"bare {type(child_limits).__name__} — wrap it: "
                f"child_limits={{'as_mb': 1024}}"
            )
        if not child_limits:
            raise ValueError(
                "child_limits must not be empty — an empty policy is a "
                "typo, not 'off' (pass None or drop the key for off)"
            )
        known = set(_CHILD_LIMITS_SPECS)
        unknown = set(child_limits) - known
        if unknown:
            raise ValueError(
                f"child_limits: unknown key(s) {sorted(unknown)} — known: "
                f"{sorted(known)}"
            )
        for key, value in child_limits.items():
            if (not isinstance(value, int) or isinstance(value, bool)
                    or value < 1):
                raise ValueError(
                    f"child_limits[{key!r}] must be a positive int, "
                    f"got {value!r}"
                )

    @staticmethod
    def _validate_capacity_check(capacity_check) -> None:
        """capacity_check: None (off) or a dict of {resource: threshold pct}.

        The issue-#63 pre-spawn sensing policy, validated with the
        same seam discipline as `_validate_child_limits` (the
        established dict-policy pattern): per-call, with_config policy
        and the class default all flow through ONE check that refuses
        BEFORE any snapshot or spawn, NEVER at child-run time. Known
        names are pinned in ``_CAPACITY_FILE_SPECS`` (memory_pct /
        pids_pct — each a percentage of the own cgroup's limit,
        defensible in one clause, see its comment); a non-dict, an
        empty dict, an unknown key or a value outside (0, 100] is
        refused with the offending piece quoted.
        """
        if capacity_check is None:
            return
        if not isinstance(capacity_check, dict):
            raise ValueError(
                f"capacity_check must be a dict of {{name: threshold}}, "
                f"got a bare {type(capacity_check).__name__} — wrap it: "
                f"capacity_check={{'memory_pct': 90.0}}")
        if not capacity_check:
            raise ValueError(
                "capacity_check must not be empty — an empty policy is "
                "a typo, not 'off' (pass None or drop the key for off)")
        unknown = set(capacity_check) - set(_CAPACITY_FILE_SPECS)
        if unknown:
            raise ValueError(
                f"capacity_check: unknown key(s) {sorted(unknown)} — "
                f"known: {sorted(_CAPACITY_FILE_SPECS)}")
        for key, value in capacity_check.items():
            if (isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not 0 < value <= 100):
                raise ValueError(
                    f"capacity_check[{key!r}] must be a number in (0, 100] "
                    f"(percent of the cgroup limit), got {value!r}")

    @staticmethod
    def _validate_run_log(run_log) -> None:
        """run_log: None (off) or a non-empty JSONL path (str | Path).

        Law-5 validation at the shared options seam, before any
        snapshot/agent work: non-path types, empty values and the
        literal "None"/"null" strings (a `run_log="None"` typo must
        not quietly create a file named None) refuse here. A path whose
        PARENT DIRECTORY does not exist passes — that honest
        RangerError fires at the first append attempt (ranger never
        creates the directory; see `_runlog.append_run_log`).
        """
        if run_log is None:
            return
        if not isinstance(run_log, (str, Path)):
            raise ValueError(
                f"run_log must be a non-empty JSONL file path "
                f"(str | Path) or None, got {run_log!r}")
        text = str(run_log).strip()
        if not text or text.lower() in ("none", "null"):
            raise ValueError(
                f"run_log must be a non-empty JSONL file path "
                f"(str | Path) or None, got {run_log!r}")

    @staticmethod
    def _validate_ov_keys(ov: dict) -> None:
        """Refuse unknown per-call keywords — pure, no world touched.

        The exact check `_resolve_run_options` runs at its seam, lifted
        out so the mutating commands can call it BEFORE any git probe
        or auto-snapshot: the seam's own law says all validation comes
        BEFORE any outside world is touched.
        """
        unknown = set(ov) - set(_RUN_KEYS)
        if unknown:
            raise TypeError(f"unknown run option(s): {', '.join(sorted(unknown))}")

    def _validate_ov(self, ov: dict) -> None:
        """Validate per-call options — PURE, no world touched.

        The full pure slice of `_resolve_run_options`, lifted out so the
        mutating commands and the loops can run it BEFORE any git
        probe, auto-snapshot or pre-loop snapshot: the seam's own law
        says ALL validation — unknown keys AND bad values alike —
        comes BEFORE any outside world is touched. Everything checked
        here needs no backend knowledge; backend resolution stays on
        the shared seam.
        """
        self._validate_ov_keys(ov)
        opts = self._merged_run_options(
            {k: getattr(self, k) for k in _RUN_KEYS}, ov)
        self._validate_skills_budget(opts.get("skills_budget"))
        self._validate_evidence(opts.get("evidence"))
        self._validate_run_log(opts.get("run_log"))
        # lean_env validation rides the same seam (issue #61) — a bad
        # value refuses before any snapshot or spawn, like the rest
        self._validate_lean_env(opts.get("lean_env"))
        # the child_limits rails validate here too (issue #62): a
        # malformed policy refuses before any snapshot or spawn
        self._validate_child_limits(opts.get("child_limits"))
        # the pre-spawn sensing policy validates here too (issue #63),
        # same seam discipline as its two policy predecessors
        self._validate_capacity_check(opts.get("capacity_check"))
        # the shared-board policies validate here too (issue #68): a
        # bad board/name/budget refuses before any snapshot or spawn
        validate_board(opts.get("board"), opts.get("board_name"))
        validate_board_budget(opts.get("board_budget"))
        # the env_deny rail validates here too, so even a mutating
        # command refuses a malformed spec before any snapshot
        _normalize_env_names("env_deny", opts.get("env_deny"))
        # safety-rail specs and dry_run's type too — pure checks only
        self._resolve_safety(ov)
        # effort's lowercasing rule lives here as well, so a bad value
        # dies before a pre-loop snapshot can leave a phantom ref
        effort = (opts.get("effort") or "medium").lower()
        if effort not in ("low", "medium", "high"):
            raise TypeError(f"effort must be low|medium|high, got {effort!r}")

    def _resolve_run_options(self, label: str, ov: dict) -> tuple:
        """Merge ctor + per-call run options into `o`; validate everything.

        Returns (opts, o, adapter, backend_name). Raises TypeError for
        unknown keywords / unknown backends / bad effort, and validates
        the safety-rail specs — all BEFORE any outside world is touched.
        """
        self._validate_ov(ov)
        opts = self._merged_run_options(
            {k: getattr(self, k) for k in _RUN_KEYS}, ov)

        backend_name = opts["backend"]
        try:
            adapter = _BACKEND_CLASSES[backend_name]()
        except KeyError:
            raise TypeError(
                f"unknown backend {backend_name!r} (registered: "
                f"{', '.join(sorted(_BACKEND_CLASSES))})"
            ) from None

        o = dict(opts)
        o["cwd"] = self.cwd  # adapters reference it for native cd flags
        # law 4 corollary: fact commands run history-independent — the
        # harness session is continuation state, so drop it for pure labels
        if label in _PURE_LABELS:
            o["session"] = None
        o["agent"] = self._effective_agent_mode(opts, ov)
        o["mode"] = None
        # effort already passed _validate_ov's low|medium|high gate; the
        # lowering here only feeds the thinking rule below
        effort = (o["effort"] or "medium").lower()
        # high effort implies thinking blocks / reasoning effort
        o["thinking"] = bool(o["thinking"] or effort == "high")
        return opts, o, adapter, backend_name

    def _effective_model(self, ov: dict, backend_name: str):
        """Model precedence: per-call > explicit ctor > env > backend.

        Resolved AFTER the effective backend is known so a per-call
        backend switch never inherits the wrong package default.
        """
        if ov.get("model") is not None:
            return ov["model"]
        if self._model_explicit is not None:
            return self._model_explicit
        env_model = os.environ.get("RANGER_MODEL")
        if env_model:
            return env_model
        if backend_name == "opencode":
            _warn_default_model()
            return DEFAULT_MODEL
        return None

    @staticmethod
    def _absorb_skill_path(p: Path, entry, prose_grants, skill_files) -> None:
        """File one skill entry: existing path(s) attach, prose grants."""
        if p.is_dir():
            found = sorted(p.glob("*.md"))
            if not found:
                raise RangerError(f"skill directory has no markdown: {p}")
            skill_files.extend(found)
        elif p.is_file():
            skill_files.append(p)
        else:
            prose_grants.append(str(entry))

    def _collect_skills(self, granted) -> tuple:
        """Split the skills allow-list into (prose_grants, skill_files).

        Existing files/dirs become attachment entries (native flag where
        the backend has one, inlined otherwise); anything else is prose —
        an operating grant injected into the prompt. Relative paths
        resolve against the AGENT's cwd, never the process cwd.
        """
        prose_grants: list[str] = []
        skill_files: list[Path] = []
        granted = granted or []
        if isinstance(granted, (str, Path)):
            granted = [granted]
        for entry in granted:
            p = Path(entry)
            if not p.is_absolute():
                # relative skill paths resolve against the AGENT's cwd —
                # the world the harness operates in — never the process cwd
                p = Path(self.cwd or str(Path.cwd())) / p
            self._absorb_skill_path(p, entry, prose_grants, skill_files)
        return prose_grants, skill_files

    def _grants_block(self, prose_grants) -> str:
        """The exact operating-grants preamble ('' without grants)."""
        if not prose_grants:
            return ""
        return (
            "## Allowed skills / operating grants for this task\n"
            + "\n".join(f"- {g}" for g in prose_grants)
            + "\n\n"
        )

    def _board_block(self, o: dict, label: str) -> str:
        """The shared-board read-back block ('' when off or pure).

        Issue #68's READ half — one thin engine hook; the contract
        lives in `ranger._board` (budget walk, framing, honesty
        rules). The "" keeps composed prompts byte-identical for pure
        labels and no-board agents alike.
        """
        if o.get("board") is None or label in _PURE_LABELS:
            return ""
        return board_block(o["board"],
                           o.get("board_budget") or self.board_budget)

    def _recall_block(self, o: dict, label: str) -> str:
        """The exact recall block ('' when recall is off for this label).

        Bounded by memory_budget, oldest-first, and it ENDS with the
        '## Current request' header — the caller appends the request.
        """
        if not o["memory"] or not self.context or label in _PURE_LABELS:
            return ""
        budget = o.get("memory_budget") or self.memory_budget
        selected, total = [], 0
        for msg in reversed(self.context):
            total += len(msg["content"]) + RECALL_MSG_OVERHEAD
            if total > budget:
                break
            selected.append(msg)
        selected.reverse()
        if not selected:
            return ""
        transcript = "\n\n".join(
            f"[{m['role']}] {m['content']}" for m in selected
        )
        return (
            "## Previous interaction in this session\n"
            + transcript + "\n\n## Current request\n"
        )

    def _effort_directive(self, effort: str) -> str:
        """The exact trailing effort directive ('' for medium)."""
        if effort == "low":
            return "\n\n(Effort directive: low — be brief, minimal ceremony.)"
        if effort == "high":
            return ("\n\n(Effort directive: high — work carefully and verify "
                    "your answer before replying.)")
        return ""

    def _compose_prompt(self, prompt: str, o: dict, label: str,
                        use_memory: bool, prose_grants: "list[str]",
                        effort: str) -> str:
        """Recall block + board block + skill grants + effort directives.

        Grants prepended first, then the shared-board read-back block
        (issue #68 — an opt-in block that is "" unless the caller
        attached a board, so the no-board composition stays
        byte-identical), then recall (bounded by memory_budget, never
        allowed to be overwritten by anything), the request, and the
        effort directive appended last. One assembly of the named
        blocks — `quote()` measures the same blocks it prices.
        """
        if not use_memory:
            return (self._grants_block(prose_grants)
                    + self._board_block(o, label)
                    + prompt + self._effort_directive(effort))
        return (self._grants_block(prose_grants)
                + self._board_block(o, label)
                + self._recall_block(o, label)
                + prompt + self._effort_directive(effort))

    def _prepare_run(self, prompt: str, label: str, ov: dict) -> dict:
        """Resolve options, recall, prompt contracts and the backend argv.

        The SHARED SEAM: the sync `_run()` and the async `_run_async()`
        execute exactly this preparation, so their argv are byte-identical
        by construction (law 1) — the async twins are a shell over the
        same contract, never a fork of it. The work lives in the named
        single-purpose helpers this method orchestrates.
        """
        opts, o, adapter, backend_name = self._resolve_run_options(label, ov)
        o["model"] = self._effective_model(ov, backend_name)
        effort = (o["effort"] or "medium").lower()
        prose_grants, skill_files = self._collect_skills(o["skills"])
        use_memory = opts["memory"]
        full_prompt = self._compose_prompt(
            prompt, o, label, use_memory, prose_grants, effort)
        cmd, full_prompt = adapter.build_cmd(o, full_prompt, skill_files)
        # per-child resource caps (issue #62): resolved HERE, at the one
        # shared prep seam — both transports then spawn the same
        # prefixed argv (law 1)
        cmd = _capped_argv(o.get("child_limits"), cmd)
        # issue #63: pre-spawn sensing at the ONE shared prep seam — a
        # measured wall is refused here for BOTH transports
        _capacity_gate(o.get("capacity_check"))
        return {
            "label": label,
            "adapter": adapter,
            "backend": backend_name,
            "cmd": cmd,
            "o": o,
            "prompt": prompt,
            "full_prompt": full_prompt,
            "use_stats": o["stats"],
            "use_memory": use_memory,
            "retries": int(opts.get("retries") or 0),
            "timeout": opts["timeout"],
            # the audit trail's costs delta baseline — captured at prep
            # so the per-run costs_delta in a run_log record covers
            # exactly this run (sync and async complete on this prep)
            "costs_before": dict(self._costs),
        }

    def _spawn_sync(self, cmd, o, prep, _finish):
        """One sync harness spawn with honest error attribution.

        Transport failures map to their true cause: a missing agent cwd
        is a caller error (RangerError), a missing CLI / broken spawn is
        a harness error (install hint attached), a timeout is a timeout.
        Identity fields (backend, adapter) come from the prep struct —
        the seam's own contract, never a re-passed copy.
        """
        backend_name, adapter = prep["backend"], prep["adapter"]
        try:
            return _popen_run(
                cmd,
                cwd=self.cwd,
                # o, not opts: adapters may fold settings into
                # the env overlay inside build_cmd (LLM_MODEL);
                # lean_env (#61) rides o through _env_from_o
                env=self._env_from_o(o),
                timeout=prep["timeout"],
            )
        except FileNotFoundError:
            if self.cwd and not Path(self.cwd).is_dir():
                _finish("✗", "red", "agent cwd does not exist")
                raise RangerError(
                    f"agent cwd does not exist: {self.cwd}"
                ) from None
            _finish("✗", "red", f"{backend_name} CLI not found")
            raise RangerHarnessError(
                f"{backend_name} CLI not found on PATH — {adapter.install_hint}"
            ) from None
        except subprocess.TimeoutExpired:
            _finish("✗", "red", f"timed out after {prep['timeout']}s")
            raise RangerTimeout(
                f"{backend_name} run timed out after {prep['timeout']}s"
            ) from None
        except OSError as exc:
            _finish("✗", "red", _clip(str(exc), UI_NOTE_CLIP))
            raise RangerHarnessError(
                f"{backend_name} run could not be spawned: {exc}"
            ) from None

    async def _kill_async(self, proc) -> None:
        """Kill one async CLI subprocess's whole process group, wait."""
        # mirrors _kill_tree, including its honest platform limit: where
        # os.killpg is absent (Windows) containment degrades to killing
        # the direct child — grandchildren may survive; POSIX platforms
        # keep the full process-group kill (start_new_session made the
        # child its own process-group leader)
        killpg = getattr(os, "killpg", None)
        try:
            if killpg is None:
                proc.kill()       # Windows degradation — see docstring
            else:
                killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), KILL_WAIT_S)
        except (OSError, asyncio.TimeoutError):
            # narrow, honest cleanup catch: the kill already happened, only
            # transport-level failures can occur here — and cleanup must
            # never mask the original exit (KeyboardInterrupt and
            # CancelledError are BaseException, so they still propagate)
            pass

    async def _spawn_async(self, cmd, o, prep):
        """One async harness spawn with honest error attribution.

        Same cause-mapping contract as `_spawn_sync`; cancellation and
        timeout kill the subprocess's whole process group. Identity
        fields come from the prep struct, like the sync twin.
        """
        backend_name, adapter = prep["backend"], prep["adapter"]
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=self.cwd,
                # o, not opts: adapters fold settings into the env
                # overlay in build_cmd; lean_env (#61) via _env_from_o
                env=self._env_from_o(o),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                stdin=asyncio.subprocess.DEVNULL,
                start_new_session=True,  # own pg → contained blast
            )
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(), prep["timeout"]
            )
        except FileNotFoundError:
            # attribute the failure to its real cause: a missing
            # agent cwd also raises FileNotFoundError from spawn
            if self.cwd and not Path(self.cwd).is_dir():
                raise RangerError(
                    f"agent cwd does not exist: {self.cwd}"
                ) from None
            raise RangerHarnessError(
                f"{backend_name} CLI not found on PATH — {adapter.install_hint}"
            ) from None
        except asyncio.TimeoutError:
            if proc is not None:
                await self._kill_async(proc)
            raise RangerTimeout(
                f"{backend_name} run timed out after {prep['timeout']}s"
            ) from None
        except asyncio.CancelledError:
            # task cancellation kills the CLI subprocess — same
            # semantics as KeyboardInterrupt on the sync path
            if proc is not None:
                await self._kill_async(proc)
            raise
        except OSError as exc:
            raise RangerHarnessError(
                f"{backend_name} run could not be spawned: {exc}"
            ) from None
        return proc, stdout_b, stderr_b

    def _complete_run(self, prep, stdout, t0) -> str:
        """Shared post-transport block: parse, ledger, telemetry, memory.

        One implementation for BOTH seams (law 1): whatever came out of
        the sync or async transport goes through the exact same
        parse_output → _record_costs → last → context pipeline. Every
        field it needs travels inside the prep struct — the seam's own
        contract, never re-passed copies of its fields.
        """
        adapter, label = prep["adapter"], prep["label"]
        use_stats, use_memory = prep["use_stats"], prep["use_memory"]
        answer, info = adapter.parse_output(stdout, use_stats)
        self._record_costs(len(prep["full_prompt"]), len(answer),
                           info, time.time() - t0)
        if use_stats and info is not None:
            self.last = {
                "label": label,
                "wall_s": round(time.time() - t0, 2),
                **info,
            }
        if use_memory:
            self.context.append({"role": "user", "content": prep["prompt"]})
            self.context.append({"role": "assistant", "content": answer})
        # the audit seam: one honest JSONL record per completed run,
        # BOTH transports land here. Last act of the seam on purpose —
        # the costs_delta it records must see the ledger AFTER the
        # merge, a memory record and the append cannot interleave
        self._run_log_ok(prep)
        # the board's WRITE half (issue #68), on the same completion
        # seam: ONE row per COMPLETED eligible dialogue run — errored
        # and interrupted runs never reach here, so they claim nothing
        post_completed_run(prep["o"], label, answer)
        return answer

    def _sync_transport(self, cmd, o, prep, _finish):
        """The sync spawn-retry loop: transport failures may re-attempt.

        Returns the successful CompletedProcess (exited 0). Retry
        policy: transport-class failures only — prompt-contract
        failures (plain RangerError) never re-attempt. Infra-classified
        failures (issue #72 widens issue #60: capacity crashes,
        transport-reset signatures, timeouts — ``is_infra_failure``)
        sleep the fixed escalating backoff
        before each respawn; every other failure respawns instantly.
        """
        retries = prep["retries"]
        attempt = 0
        while True:
            try:
                proc = self._spawn_sync(cmd, o, prep, _finish)
                if proc.returncode != 0:
                    _finish("✗", "red", _clip(proc.stderr, UI_NOTE_CLIP) or f"exit {proc.returncode}")
                    raise _run_failed(prep["backend"], proc.returncode,
                                      proc.stderr,
                                      capped=bool(o.get("child_limits")))
                # issue #32: a structured parser that recognized NOTHING
                # from non-empty output is honest-refused inside the
                # retry loop — silent schema drift retries like any
                # other malformed-output harness failure
                prep["adapter"].check_output_schema(proc.stdout,
                                                   prep["use_stats"])
                return proc
            except (RangerTimeout, RangerHarnessError) as exc:
                if attempt < retries:
                    attempt += 1
                    _finish("↻", "yellow", f"retry {attempt}/{retries}: {_clip(str(exc), UI_RETRY_CLIP)}")
                    # infra-classified failures (issue #72 widens
                    # issue #60: capacity crashes, transport-reset
                    # signatures, timeouts — is_infra_failure) pace
                    # the respawn on the shared escalating schedule;
                    # every other failure keeps today's instant respawn
                    _capacity_pause(exc, attempt)
                    continue
                raise

    def _run(self, prompt: str, label: str = "run", **ov) -> str:
        prep = self._prepare_run(prompt, label, ov)
        backend_name = prep["backend"]
        cmd, o = prep["cmd"], prep["o"]

        # live progress UI — stderr only; never a TTY in tests/pipes
        use_ui = o["pretty"] and getattr(sys.stderr, "isatty", lambda: False)()
        spinner = None
        t0 = time.time()
        if use_ui:
            spinner = _spinner_cls()(label, prompt)
            spinner.start()

        def _finish(mark: str, color: str, note: str = "") -> None:
            if not use_ui:
                return
            if spinner:
                spinner.stop()
            mm, ss = divmod(int(time.time() - t0), SECONDS_PER_MIN)
            note_part = f" {_c('·', 'dim')} {_clip(note, RUN_NOTE_CLIP)}" if note else ""
            head = f"  {_c(mark, color)} {_c(label, color)}"
            tail = (f" {_c('·', 'dim')} {_c(f'{mm:02d}:{ss:02d}', 'dim')}"
                    f"{note_part}\n")
            sys.stderr.write(head + tail)
            sys.stderr.flush()

        _LOG.debug("run start · label=%s model=%s backend=%s",
                   label, o["model"], backend_name)

        try:
            proc = self._sync_transport(cmd, o, prep, _finish)
            answer = self._complete_run(prep, proc.stdout, t0)
            first = answer.splitlines()
            _finish("✓", "green", _clip(first[0], UI_NOTE_CLIP) if first else "")
            return answer
        except KeyboardInterrupt:
            # Ctrl+C / kernel interrupt: the transport seam already killed
            # the child's whole session; print an honest ✗ line and
            # propagate — the finally clause below retires the spinner (a
            # leaked spinner thread ticks forever, wedging notebooks' stderr)
            # no run_log record: an interrupted run never completed
            _finish("✗", "red", "interrupted by user")
            raise
        except RangerError as exc:
            # a refused/errored run is audit evidence too: one honest
            # error record naming the exception class, best-effort so a
            # broken log never masks the original failure (law 5)
            self._run_log_error(prep, exc)
            raise
        finally:
            # fires on EVERY exit path — success, error, interrupt — so the
            # spinner thread can never outlive the call
            _LOG.debug("run finish · label=%s model=%s duration=%.2fs",
                       label, o["model"], time.time() - t0)
            if spinner is not None:
                spinner.stop()

    async def _async_transport(self, cmd, o, prep):
        """The async spawn-retry loop: transport failures may re-attempt.

        Returns decoded (stdout, stderr) of the successful run (exit
        0). Retry policy mirrors `_sync_transport`: transport-class
        failures only — plain RangerError never re-attempts, and
        infra-classified failures (issue #72 widens issue #60:
        capacity crashes, transport-reset signatures, timeouts)
        sleep the same fixed escalating backoff before each respawn.
        """
        retries = prep["retries"]
        attempt = 0
        while True:
            try:
                proc, stdout_b, stderr_b = await self._spawn_async(
                    cmd, o, prep)
                stdout = stdout_b.decode("utf-8", errors="replace")
                stderr = stderr_b.decode("utf-8", errors="replace")
                if proc.returncode != 0:
                    raise _run_failed(prep["backend"], proc.returncode,
                                      stderr,
                                      capped=bool(o.get("child_limits")))
                # issue #32 twin of the sync seam: refuse silent schema
                # drift inside the retry loop, exactly like _sync_transport
                prep["adapter"].check_output_schema(stdout, prep["use_stats"])
                return stdout, stderr
            except (RangerTimeout, RangerHarnessError) as exc:
                if attempt < retries:
                    attempt += 1
                    _LOG.info("run_async retry %d/%d · %s",
                              attempt, retries, _clip(str(exc), UI_RETRY_CLIP))
                    # infra-classified failures (issue #72 widens
                    # issue #60: capacity crashes, transport-reset
                    # signatures, timeouts) pace the respawn with the
                    # same escalating schedule — one seam, one schedule
                    await _capacity_pause_async(exc, attempt)
                    continue
                raise

    async def _run_async(self, prompt: str, label: str = "run", **ov) -> str:
        """Async shell over the SAME run contract as `_run()`.

        Same frozen prompt, same resolved options, byte-identical argv —
        the preparation is literally the shared `_prepare_run()` seam;
        only the process spawn/kill is asyncio here (no live spinner:
        stderr progress is a sync-screen concern). Cancellation kills
        the CLI subprocess, mirroring the KeyboardInterrupt semantics
        of the sync path, and record/telemetry state behaves exactly
        the same.
        """
        prep = self._prepare_run(prompt, label, ov)
        backend_name = prep["backend"]
        cmd, o = prep["cmd"], prep["o"]
        t0 = time.time()

        _LOG.debug("run_async start · label=%s model=%s backend=%s",
                   label, o["model"], backend_name)

        try:
            stdout, _stderr = await self._async_transport(cmd, o, prep)
            return self._complete_run(prep, stdout, t0)
        except asyncio.CancelledError:
            # cancelled before completion — no run_log record: an
            # interrupted run never completed (mirrors KeyboardInterrupt)
            _LOG.debug("run_async cancelled · label=%s duration=%.2fs",
                       label, time.time() - t0)
            raise
        except RangerError as exc:
            # the async twin of the sync seam's error record — one
            # honest best-effort record, then the exception travels on
            self._run_log_error(prep, exc)
            raise
        finally:
            _LOG.debug("run_async finish · label=%s model=%s duration=%.2fs",
                       label, o["model"], time.time() - t0)
