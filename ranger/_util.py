"""Shared constants, exceptions and small helpers for the whole package."""
from __future__ import annotations

import logging
import fnmatch
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

DEFAULT_MODEL = "openrouter/anthropic/claude-sonnet-4.5"

# Module-level logger. ranger configures NO handlers: stdlib logging's
# last-resort stderr handler (or the host app's own config) decides where
# records go. The pretty stderr spinner UI is separate and untouched.
_LOG = logging.getLogger("ranger")

_RUN_KEYS = (
    "model", "timeout", "auto", "session", "agent", "mode", "title", "thinking",
    "pretty", "memory", "skills", "effort", "stats", "backend", "memory_budget",
    "retries", "env", "allow", "deny", "dry_run", "skills_budget",
    "evidence", "env_deny", "run_log", "lean_env", "child_limits",
    "capacity_check", "board", "board_name", "board_budget",
    # issue #74: opt-in idempotent replay guard for effectful commands
    "idempotent_effectful",
)

# Quote/clip lengths (chars) — one named place per frozen number, so an
# evidence policy or UI width change is a one-line edit.
ANSWER_EXCERPT = 300      # agent reply quoted in error evidence (law 5)
ROW_EXCERPT = 150         # one offending row quoted in error evidence
RAISED_PATHS_LISTED = 8    # violation paths listed in a do() rails error
UI_NOTE_CLIP = 90         # stderr/first-line shown in live progress marks
UI_RETRY_CLIP = 70        # exception text shown in retry progress lines
LOG_SHA_CLIP = 10          # commit sha prefix in log lines
LOG_MSG_CLIP = 60          # commit message shown in log lines

# quote()'s input-token estimate: chars divided by this rough divisor.
# Plainly an estimate, never a bill — output tokens are unguessable.
APPROX_CHARS_PER_TOKEN = 4

# Subprocess timeouts (seconds) and post-kill grace waits.
KILL_WAIT_S = 5          # cleanup grace after SIGKILL (transport only)
MODELS_TIMEOUT_S = 60    # `models` listing call per backend

# Recall accounting: per-message overhead added alongside content length.
RECALL_MSG_OVERHEAD = 16

# The harness's OWN session-identity variables (issue #60): the parent
# runtime (an opencode-orchestrated process, typically) sets these to
# bind back to its session, and a spawned harness child that inherits
# one can recursively ATTACH to the orchestrator's session. ranger
# strips them from every child unconditionally — see
# EngineMixin._child_env. Deliberately minimal: add a name here ONLY
# when the parent's runtime demonstrably sets it for session binding.
SESSION_ENV_STRIP = ("OPENCODE_SESSION_ID",)

# The curated LEAN child-env allowlist (issue #61): exactly what a CLI
# harness (opencode/codex/pi/claude/openhands and the shells they
# spawn) needs to RUN — nothing any harness merely LIKES. Each entry
# defended:
#   PATH     — exec the CLI binary and every tool it spawns
#   HOME     — the runtime's default config/state/cache home
#              (~/.config, ~/.local/share; the XDG defaults derive
#              from HOME, so an XDG_* override is a want, not a need)
#   LANG     — the child's default locale; without it tools can fall
#              back to POSIX/ASCII and garble non-ASCII text
#   LC_*     — handled as a FAMILY (prefix match below): glibc reads
#              any LC_* name (LC_ALL, LC_CTYPE, even an exotic
#              LC_FOO) to switch locale categories, so the family is
#              forwarded whole rather than by exact name
#   TERM     — harnesses and their tools query it even headless
#              (a missing TERM trips readline/tui initializers)
#   TMPDIR   — temp-file scratch space
#   SHELL    — shells/agents read $SHELL for their spawn default
#   USER
#   LOGNAME  — process identity tools echo back in reports/diffs
# Deliberately OUT: OPENCODE_* and every other session/plugin/MCP-ish
# name (stripping the inherited-config fleet multiplier IS the point —
# the explicit opt-in channel for a needed extra var is env=), API
# tokens (env= can add them per call), XDG_* (HOME covers defaults),
# COLUMNS/LINES and other terminal furniture. If a real use case
# breaks, the caller adds the var via env= — the frozen list is the
# 0.11.0 default-flip candidate (issue #61), so it stays minimal and
# defended, never widened behind the caller's back.
_LEAN_ENV_KEYS = ("PATH", "HOME", "LANG", "TERM", "TMPDIR", "SHELL",
                  "USER", "LOGNAME")
# locale family names matched by PREFIX: all LC_* pass (documented
# family semantics — see _LEAN_ENV_KEYS above)
_LEAN_ENV_PREFIXES = ("LC_",)

# Capacity-crash classification (issue #60): returncode -6 is SIGABRT
# — a Bun/JSC abort on a failed allocation under a memcg limit — and
# these stderr signatures name thread/resource exhaustion (pids or
# threads limit: EAGAIN). ENVIRONMENT pressure, not a prompt/model
# failure. Matched case-insensitively as substrings of the child's
# combined stderr.
SIGABRT_RC = -6
CAPACITY_STDERR_MARKERS = ("failed to start http client thread", "eagain")

# Transport-reset classification (issue #72): the connection between
# the harness child and the model provider died mid-stream. Field
# evidence class from the issue, verbatim: "Error: Transport:
# ECONNRESET: The socket connection was closed unexpectedly". The
# three members are ONE event named three ways — each defended:
#   econnreset                         — the errno token itself, as
#                                        JS/TS SDKs print it; the
#                                        provider's edge reset the TCP
#                                        connection mid-run
#   socket connection was closed
#   unexpectedly                       — the SDK's human phrasing of
#                                        the same reset, printed right
#                                        after the token in the very
#                                        evidence line
#   connection reset by peer           — the POSIX strerror of
#                                        ECONNRESET, as C-minded
#                                        tools render the same reset
# NETWORK transience, never a verdict about the content — the run died
# before any answer existed, so retrying paces into transience instead
# of laundering a provider hiccup as a model failure. Matched
# case-insensitively as substrings of the child's combined stderr,
# exactly like CAPACITY_STDERR_MARKERS.
TRANSPORT_STDERR_MARKERS = ("econnreset",
                            "socket connection was closed unexpectedly",
                            "connection reset by peer")

# Escalating backoff (seconds) before a respawn attempt after an
# INFRA-classified failure: retry 1 waits 2s, retry 2 waits 8s, retry 3
# and every later one wait 30s — memcg pressure takes tens of seconds
# to drain, so the schedule escalates into the magnitude the issue-#60
# fleet deployed in the field (30–60s consumer-level sleeps). Issue
# #72 widened the SAME schedule (same name, same milestones — capacity
# semantics unchanged) to every failure `is_infra_failure()` classifies:
# capacity crashes, transport-reset signatures and `RangerTimeout` are
# all transient pressure, and a sibling schedule would fork pacing for
# which no field evidence exists (law 1: one seam, one schedule).
# Pacing only — the final error after retries is the same honest
# failure (law 3); every other harness failure keeps today's instant
# respawn.
CAPACITY_BACKOFF_S = (2.0, 8.0, 30.0)

# Per-child resource caps (issue #62): the honest minimal set of
# rlimits a child_limits policy may pin on one harness child — each
# key defensible in one clause (kernel semantics documented where the
# policy is applied, ranger/_engine.py, and in docs/API.md):
#   as_mb   — RLIMIT_AS in MiB: a runaway allocator dies at ITS limit
#             instead of tripping the fleet's shared memcg (issue #62)
#   cpu_s   — RLIMIT_CPU in seconds: a CPU spin becomes a loud SIGXCPU
#             death instead of burning the slot until the timeout
#   nproc   — RLIMIT_NPROC: caps fork storms (Linux counts per-user,
#             see the docstring — the whole fleet shares one uid count)
#   nofile  — RLIMIT_NOFILE: caps file-descriptor leaks
# The value maps to (prlimit flag, multiplier to the kernel unit) —
# argv order is the dict's alphabetical key order, so the built prefix
# is deterministic for a given policy.
_CHILD_LIMITS_SPECS = {
    "as_mb": ("--as=", 1024 * 1024),
    "cpu_s": ("--cpu=", 1),
    "nofile": ("--nofile=", 1),
    "nproc": ("--nproc=", 1),
}

# the util-linux wrapper binary the caps ride on (PRLIMIT_BIN(1))
PRLIMIT_BIN = "prlimit"

# Cap-death returncodes (issue #62): SIGKILL (-9) and SIGXCPU (-24)
# are classified capacity ONLY under an explicit child_limits policy —
# without one, -9/-24 keep today's unclassified behavior (a kernel
# OOM-kill or an operator kill is not automatically the child's cap).
SIGKILL_RC = -9
SIGXCPU_RC = -24
CAP_LIMIT_RCS = (SIGKILL_RC, SIGXCPU_RC)

# Live progress rendering: elapsed clock and clipped note/preview texts.
SECONDS_PER_MIN = 60     # mm:ss elapsed divisor (progress + spinner)
RUN_NOTE_CLIP = 84       # live-run note shown next to the progress mark
SPINNER_PREVIEW_CLIP = 40
SPINNER_FRAME_S = 0.1    # spinner frame interval

# Evidence clips quoted into results/errors.
GATE_OUT_CLIP = 400      # gate stdout+stderr shown in gate() result
DIAGNOSIS_CLIP = 800     # diagnosis fed to fix() rounds
CLAIM_CLIP = 80          # one claim truncated in verify_claims logs

# Generated-file names for write()/ensure_written().
SLUG_CLIP = 40           # task slug kept in the generated filename
UUID_HEX_CLIP = 6        # uuid hex suffix in generated filenames
SNAP_HEX_CLIP = 8        # uuid hex suffix in snapshot git-index names
SNAP_TIME_DECIMALS = 3   # snapshot timestamp precision

# git status --porcelain v1 record anatomy: "XY <path>" (or, with -z,
# "XY<path>\0"), path starts at col 3; a shorter record carries no path.
PORCELAIN_MIN = 4
PORCELAIN_PATH_AT = 3

def _normalize_patterns(name: str, value) -> "list[str] | None":
    """Validate an allow/deny spec: None, or a non-empty list of path globs."""
    if value is None:
        return None
    if isinstance(value, (str, Path)):
        got = type(value).__name__
        example = f"{name}=[{value!r}]"
        raise TypeError(
            f"{name} must be a list of glob patterns, got a bare {got} "
            f"— wrap it: {example}"
        )
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{name} must be a list of glob patterns, got {value!r}")
    pats = []
    for p in value:
        if not isinstance(p, (str, Path)):
            raise TypeError(f"{name} patterns must be str/Path, got {p!r}")
        pats.append(str(p))
        if not pats[-1]:
            raise ValueError(f"{name} must not contain empty patterns")
    return pats or None

def _normalize_env_names(name: str, value) -> "list[str] | None":
    """Validate an env-NAME deny spec: None, or a non-empty list of names."""
    if value is None:
        return None
    if isinstance(value, str):
        raise TypeError(
            f"{name} must be a list of environment names, got a bare "
            f"{type(value).__name__} — wrap it: {name}=[{value!r}]"
        )
    if not isinstance(value, (list, tuple)):
        raise TypeError(
            f"{name} must be a list of environment names, got {value!r}")
    names = []
    for n in value:
        if not isinstance(n, str):
            raise TypeError(f"{name} entries must be str, got {n!r}")
        names.append(n)
        if not names[-1]:
            raise ValueError(f"{name} must not contain empty names")
    return names or None


def _path_matches(path: "Path | str", patterns, root=None) -> bool:
    """True when the path hits any glob — repo/cwd-relative or absolute."""
    p = Path(path)
    if p.is_absolute():
        forms = [p.resolve().as_posix()]
        if root:
            try:
                forms.append(p.resolve().relative_to(
                    Path(root).resolve()).as_posix())
            except ValueError:
                pass
    else:
        forms = [p.as_posix(),
                (Path(root or Path.cwd()) / p).as_posix()]
    return any(
        fnmatch.fnmatch(form, pat)
        for pat in (patterns or [])
        for form in forms
    )


def _porcelain_changed_z(out: str) -> "dict[str, str]":
    """Map every changed path -> its XY status pair from `-z` records.

    Same parsing rules as `_porcelain_paths_z` (which is built on this):
    -z records are NUL-terminated and never quoted, so paths with
    spaces, non-ASCII names and uppercase rename/copy records survive
    intact. A rename/copy record (X or Y is R/C) carries BOTH paths —
    `git status --porcelain -z` emits the NEW path first, then the old
    one (`"R  new\\0old\\0"`) — and both sides inherit the record's XY
    pair, so a change AWAY from a rail path looks like its own change.
    """
    changed: "dict[str, str]" = {}
    fields = out.split("\0")
    i = 0
    while i < len(fields):
        rec = fields[i]
        i += 1
        if len(rec) < PORCELAIN_MIN:
            continue
        xy = rec[:PORCELAIN_PATH_AT - 1]
        p = rec[PORCELAIN_PATH_AT:].rstrip("/")
        if p:
            changed[p] = xy
        # rename/copy: the record owns the NEXT field too (the old path)
        if ("R" in rec[:2] or "C" in rec[:2]) and i < len(fields):
            old = fields[i].rstrip("/")
            i += 1
            if old:
                changed[old] = xy
    return changed


def _porcelain_paths_z(out: str) -> "list[str]":
    """Every changed path from `git status --porcelain -z` (issue #25).

    -z records are NUL-terminated and never quoted, so paths with
    spaces, non-ASCII names and rename `old -> new` arrows survive
    intact. A rename/copy record (X or Y is R/C) carries BOTH paths —
    real `git status --porcelain -z` emits the NEW path first, then
    the old one (`"R  new\\0old\\0"`) — and a rename counts as touching
    both sides: moving a file AWAY from a denied path or INTO one is
    equally outside the rails. Every other record is one path.
    """
    return list(_porcelain_changed_z(out))


def _rails_delta_z(baseline: "dict[str, str]",
                   post: "dict[str, str]") -> "dict[str, str]":
    """The post-run records' DELTA vs the pre-run baseline (issue #25).

    A path counts as touched by the round when it is NEW to the
    baseline, or when its XY status pair CHANGED vs its baseline
    entry. Deletions count too (issue #47): a baseline path captured
    as `??` (untracked) that is ABSENT from the post-run records was
    DELETED by the round — its record simply vanished, so key-diffing
    the two maps is the only way the rails can see it. Only untracked
    baseline entries get that lift: a deleted TRACKED file keeps a
    ` D` record in the post-run map, so the XY-change rule above
    already judges it — lifting it too would double-count the path.
    Both arguments are `{path: XY}` maps from `_porcelain_changed_z`.
    """
    delta = {p: xy for p, xy in post.items()
             if baseline.get(p) != xy}
    for p, xy in baseline.items():
        if xy == "??" and p not in post:
            delta[p] = xy        # deleted by the round: judged as touched
    return delta


class RangerError(RuntimeError):
    """Raised when the underlying opencode run fails."""


class RangerTimeout(RangerError):
    """Raised when a run exceeds its `timeout`.

    A subclass of `RangerError`, so existing `except RangerError` code
    keeps working unchanged.
    """


class RangerHarnessError(RangerError):
    """Raised when the harness CLI is missing or fails unexpectedly.

    Covers a CLI that is not on PATH, cannot be spawned, or exits with
    an unexpected failure. Subclass of `RangerError`, so existing
    `except RangerError` code keeps working unchanged.

    ``capacity`` (class default ``False``) is True when the failure
    signature is ENVIRONMENT pressure, not a prompt/model failure: the
    child died on SIGABRT (returncode -6 — a Bun/JSC
    failed-allocation abort under a memory cgroup limit) or its stderr
    names thread/resource exhaustion ("Failed to start HTTP Client
    thread", "EAGAIN"). ONE shape at the shared transport seam (law 5):
    deliberately not a subclass — callers read ``exc.capacity`` to
    decide retry PACING (the transport sleeps an escalating backoff
    before respawning into the same wall), while the class and the
    final error after retries stay exactly today's honest failure.

    ``transport`` (class default ``False``, issue #72) is True when
    the failure signature is a connection-level reset between the
    harness child and the model provider — stderr names ECONNRESET /
    "socket connection was closed unexpectedly" / "connection reset
    by peer" (the FROZEN marker tuple lives beside the capacity one:
    ``TRANSPORT_STDERR_MARKERS``). A DISTINCT attribute, never folded
    into ``capacity``: ``.capacity`` is the issue-#60 machine contract
    (memcg/thread exhaustion) and its docs/tests stay byte-true, while
    a provider-side socket reset is a different species of transience
    (network, not cgroup). Callers should not branch on either flag
    directly — ``ranger.is_infra_failure()`` is the one umbrella.
    """

    capacity = False
    transport = False


class RangerCapacityError(RangerError):
    """Raised when PRE-SPAWN capacity sensing refuses the run (issue #63).

    The caller's ``capacity_check`` policy measured the process's OWN
    cgroup v2 limits at the shared prep seam (before ANY harness
    child is spawned) and usage is already past the policy's
    threshold — launching a child just to watch it die is the
    dishonest alternative. The message carries the MEASURED numbers
    (current, max, percentage) plus a sizing suggestion.

    Deliberately NOT a ``RangerHarnessError`` (and never
    ``capacity=True``): that family classifies POST-RUN crash
    signatures and paces retries, while this is a distinct PRE-SPAWN
    refusal that is an honest failure — it does NOT count as a model
    failure and is NEVER retried (a retry would burn budget into a
    wall the check can already measure), so the transport retry loops
    do not catch it. Still a ``RangerError`` subclass, so existing
    ``except RangerError`` handlers keep working unchanged.
    ``is_infra_failure()`` classifies it True (environment pressure,
    never the content's fault) with the caveat documented there: pace
    it at caller scale as a shed-load signal, never an instant
    respawn — the transport already refuses to re-attempt it.
    """


def is_infra_failure(exc: BaseException) -> bool:
    """True when ``exc`` is an INFRA failure — retryable pressure,
    never a verdict about the content (issue #72's ONE caller-side
    check for scale callers).

    The question a wave-shaped caller (growth-loop shaped, like the
    grow.py fleet this issue was filed for) needs answered per raised
    exception: "is this INFRA_RETRYABLE (not the content's fault) or
    is it everything else (a substantive result / the caller's own
    bug)?" One check, no per-class branches. Truth table:

    | Exception | Verdict | Why |
    |---|---|---|
    | `RangerHarnessError` with ``.capacity`` | True | issue #60: SIGABRT / thread-exhaustion — environment pressure |
    | `RangerHarnessError` with ``.transport`` | True | issue #72: ECONNRESET-class connection reset — network transience |
    | `RangerTimeout` | True | a timeout says NOTHING about content quality — the run was killed by the clock, never judged; retry it and NEVER count it toward a substantive-reject budget |
    | `RangerCapacityError` | True, with a caveat | measured-full pre-spawn refusal (issue #63): environment pressure, so it is never a substantive verdict — but the transport retry loops deliberately NEVER re-attempt it (a retry would burn budget into a wall the check can already measure). Treat it as "infra, shed load": pace it at caller scale and come back when the box drains, never as an instant-respawn retry |
    | any other `RangerError` | False | prompt-contract/parse failures — the content (or the caller's prompt) IS the problem |
    | `RangerHarnessError` with neither flag | False | an honest ordinary harness failure (bad exit, missing CLI, schema drift) — not classified transience |
    | non-Ranger exceptions | False | caller-side failures are the caller's to classify (see the issue-#72 recipe: caller-side infra like malformed review JSON is classified by CALLER rules next to this predicate, never guessed here) |

    Design (defended): no ``.infra`` umbrella ATTRIBUTE.
    ``.capacity`` and ``.transport`` stay two honest, narrowly
    measured machine facts; THIS predicate is the umbrella — so the
    #60 ``.capacity`` contract stays byte-true (an ECONNRESET never
    sets it), no attribute triples in classification, and a future
    infra class is one new flag plus one row here instead of a
    semantics-breaking rework of an existing flag. Mirrors the family's
    shape rule: classify the failure at the shared seam
    (``_run_failed``), read it through ONE documented public check.
    """
    if isinstance(exc, RangerTimeout):
        return True
    if isinstance(exc, RangerCapacityError):
        return True
    if isinstance(exc, RangerHarnessError):
        return bool(exc.capacity or exc.transport)
    return False


# ---------------------------------------------------------------------- #
# live terminal UI (stderr only; auto-off outside a TTY; NO_COLOR honored)

_NO_COLOR = bool(os.environ.get("NO_COLOR"))
_RESET = "\033[0m"
_COLORS = {"cyan": "\033[36m", "green": "\033[32m", "red": "\033[31m",
           "dim": "\033[2m", "bold": "\033[1m"}


def _c(text: str, color: str) -> str:
    if _NO_COLOR:
        return text
    return f"{_COLORS.get(color, '')}{text}{_RESET if color in _COLORS else ''}"


def _clip(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _kill_tree(proc: "subprocess.Popen") -> None:
    """Kill a start_new_session child AND its whole process group.

    Best-effort by design: a dead or already-reaped process must not
    turn cleanup into a new failure. Reap afterwards so the child never
    lingers as a zombie.

    Honest platform limit: without ``os.killpg`` (Windows) containment
    degrades to killing the DIRECT child only — grandchildren the CLI
    spawned may escape the blast; POSIX platforms keep the full
    process-group kill.
    """
    killpg = getattr(os, "killpg", None)
    try:
        if killpg is None:
            # Windows degradation: no process groups to signal — the
            # direct child dies, grandchildren may survive
            proc.kill()
        else:
            # start_new_session=True made proc.pid the process-group
            # leader, so one killpg reaches the shell AND its pipeline
            killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    try:
        proc.communicate(timeout=KILL_WAIT_S)
    except (subprocess.TimeoutExpired, OSError):
        # narrow, honest cleanup catch: only transport-level failures occur
        # here — cleanup must never mask the original exception
        pass


def _interrupt_payload(caller: str, partial: dict) -> str:
    """Human-readable cancel note for a loop interrupted mid-flight.

    Cancellation is honest by construction: nothing is claimed achieved
    ("survived": None / achieved False) — but the progress already paid
    for survives in the message instead of evaporating.
    """
    return (f"{caller}() cancelled — nothing claimed complete; "
            f"partial state: {partial!r}")


class _Spinner:
    """One morphing terminal line per command, opencode-wizard style.

    While running:  `⠹ search · TODO items in this… · 00:03`
    Stopped: the line is cleared so _run can print the final ✓/✗ line.
    """

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, label: str, preview: str) -> None:
        self._label = _c(label, "cyan")
        self._preview = _clip(preview, SPINNER_PREVIEW_CLIP)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._spin, daemon=True)

    def _spin(self) -> None:
        start = time.time()
        i = 0
        while not self._stop.is_set():
            mm, ss = divmod(int(time.time() - start), SECONDS_PER_MIN)
            frame = _c(self.FRAMES[i % len(self.FRAMES)], 'cyan')
            dot = _c('·', 'dim')
            clock = _c(f'{mm:02d}:{ss:02d}', 'dim')
            head = f"\r  {frame} {self._label}"
            mid = f" {dot} {self._preview}"
            tail = f" {dot} {clock}   "
            sys.stderr.write(head + mid + tail)
            sys.stderr.flush()
            self._stop.wait(SPINNER_FRAME_S)
            i += 1
        sys.stderr.write("\r\033[K")
        sys.stderr.flush()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1)


