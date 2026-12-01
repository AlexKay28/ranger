"""Opt-in run audit log (issue #18): one honest JSONL record per COMPLETED run.

After a multi-day loop session `agent.costs` is cumulative and
`agent.last` is one deep — there was no durable evidence of WHAT ran.
`run_log=<path>` (a run option: per-call, `with_config` policy, or the
instance attribute) turns on an append-only JSONL file: every completed
agent run (sync and async transports, so every until/resolve/fix round
too) and every completed gate() evaluation appends exactly one record
carrying a timestamp, the label, backend + model, a prompt DIGEST (char
count + SHA-256 prefix — never the text; the log must not leak prompt
contents), the last gate verdict when one exists, an error class when
the run refused/errored, and the per-run costs delta.

Law 4: ranger never reads the log back for anything ambient — it is
evidence for the CALLER's tools, not hidden runtime state. The ONE
policy-gated exception (issue #74): with `idempotent_effectful` on
(see "Idempotent effectful retries" in docs/API.md), the replay guard
reads the log back to decide whether a retried effectful run's work
already landed — the log is then the store, by explicit opt-in.
Issue #75 completes the evidence contract: every record carries
`prev`, the SHA-256 digest of the previous row's on-disk JSON line
(the first row digests the FROZEN `CHAIN_GENESIS` sentinel), so the
file is a tamper-evident hash CHAIN — a deleted, reordered or
edited row breaks a link `verify_chain` (below) can pinpoint. The
chain adds ONE key per row and nothing else; consumers that ignore
unknown keys are unaffected, and with no `run_log` anywhere nothing
changes at all. `verify_chain` is caller-tooling ONLY — never called
inside the library (law 4 holds). Row-size truth (post-0.12.0
review): every append is checked against the FROZEN `_MAX_ROW_BYTES`
cap — within the cap one row is one buffered write ahead of the
fsync (a crashed process cannot tear it), an over-cap row refuses
loudly (strict) or skips with a logged reason (best-effort), and the
two unbounded caller-text fields (`predicate`, `last_gate` output)
are clipped with an honest marker so legitimate rows stay under the
cap.
Issue #76 completes the loop evidence story: every FINISHED
bounded loop (until/resolve/fix, both transports) appends ONE
loop-outcome record (`loop_outcome_record` below) carrying the
caller's declared predicate text + `digest_prefix` digest beside
the final verdict — the definition-of-done trail.
Data: everything the appender writes is BUILT here too — the
per-run record seam (`run_record`/`log_run_ok`/`log_run_error`) and
the issue-#74 digest helpers (`target_digest`,
`read_effect_records`, the effectful labels' envelope/before/after
fields) live in the same module as their writer (one home, one
digest family).
Law 5: the value is validated
on the shared options seam; a missing parent directory is an honest
RangerError at the first append attempt (ranger refuses to create it).
OFF by default: no `run_log` anywhere means zero behavior change and
zero filesystem effects.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from ._util import _LOG, RangerError
from ._contracts import _EFFECT_LABELS

#: hex chars of the SHA-256 prefix recorded per prompt — enough to
#: identify and match runs, never enough to reconstruct their contents
SHA_PREFIX = 16

#: the ledger keys every costs_delta carries (the agent.costs shape)
_DELTA_INT_KEYS = ("calls", "chars_in", "chars_out")

#: FROZEN chain genesis (issue #75): the `prev` digest of the FIRST
#: row — sha256 of this documenting literal. Changing the literal (or
#: the digest recipe) changes every chain ever written, so it is
#: pinned by test: dead frozen, like a prompt template (law 2).
CHAIN_GENESIS = hashlib.sha256(
    b"ranger.runlog.genesis.v1").hexdigest()

#: bytes of tail read per append to find the previous row's line —
#: grown by `_TAIL_GROWTH` until a full line boundary is in hand, so
#: a last line larger than the window (a fat `last_gate` output) can
#: never be mis-digested
_TAIL_WINDOW = 8192

#: the tail-read window's growth factor while no line boundary is in
#: hand (named for pcina's hardcode gate — a recipe constant, frozen)
_TAIL_GROWTH = 8

#: FROZEN row-size cap (review round after 0.12.0): the largest row
#: the log accepts, in UTF-8 bytes INCLUDING the trailing newline.
#: `open(path, "a")` hands the writer an 8192-byte stdio buffer —
#: `_TAIL_WINDOW`'s own size — so a row of at most 4096 bytes plus its
#: newline flushes as ONE write(2) ahead of the fsync; an over-cap
#: row could straddle two write(2) calls before the fsync, where a
#: crash leaves a torn record. 4096 = `_TAIL_WINDOW // 2` is the
#: honest seam: roomy for every record ranger builds (the two
#: unbounded caller-text fields are clipped to half of it, leaving
#: >1.5 KB of headroom around the flattened record) while keeping
#: every row far from the flush boundary. Strict appends REFUSE an
#: over-cap row loudly (law 3); best-effort appends skip it and log
#: why — a torn row would only ever be detectable, never preventable.
#: Side effect (bounds the pathological tail growth of the review):
#: `_MAX_ROW_BYTES` is half `_TAIL_WINDOW`, so every row ranger writes
#: fits the tail reader's FIRST window — `_tail_window_lines`' growth
#: loop is reachable only by foreign or forged over-window lines.
_MAX_ROW_BYTES = _TAIL_WINDOW // 2

#: FROZEN clip budget for the two unbounded caller-text fields a row
#: can carry — the loop outcome's `predicate` (the caller's declared
#: bar, issue #76) and the riding `last_gate` output (a gate CLI's
#: text; a fat failing test suite's output is the REACHABLE case).
#: Half of `_MAX_ROW_BYTES`, so the flattened record stays
#: comfortably under the row cap. The clip is MARKED, never silent.
_EVIDENCE_CLIP_BYTES = _MAX_ROW_BYTES // 2

#: the honest truncation marker: a clipped field ends with this, and
#: the row also carries a boolean key so tools can tell without
#: parsing prose. Frozen like a prompt template (law 2).
_EVIDENCE_CLIP_MARK = " …[clipped]"

#: in-process chain-append mutex: the read-tail + append pair must be
#: atomic or two par_map/async completions could both chain onto the
#: same predecessor. Never held across I/O waits longer than the pair.
_CHAIN_LOCK = threading.Lock()


def digest_prefix(text: str) -> str:
    """SHA-256 hexdigest prefix (SHA_PREFIX chars) of a rendered prompt.

    Prompts embed code, file bodies and caller prose; the run log must
    never carry their TEXT. The char count plus this prefix identifies
    a run honestly and lets a caller diff two runs' prompts.
    """
    return hashlib.sha256(
        text.encode("utf-8", errors="replace")).hexdigest()[:SHA_PREFIX]


def utc_now_iso() -> str:
    """UTC timestamp for a record, ISO 8601 with offset."""
    return datetime.now(timezone.utc).isoformat()


def _line_digest(line: bytes) -> str:
    """sha256 of ONE row's on-disk JSON line (FROZEN recipe, issue #75).

    The digest covers the row AS WRITTEN: the exact bytes between the
    newlines, UTF-8 — the writer serializes with the one frozen recipe
    below (`json.dumps(record, ensure_ascii=False)`, insertion order,
    `prev` injected last) and `verify_chain` recomputes from the raw
    line, so the two can never drift apart. A newline is NOT part of
    the digest (the tail reader sees predecessor lines without it);
    any change to the serialization recipe or this digest changes
    every chain — pinned by test, frozen like a prompt template.
    """
    return hashlib.sha256(line).hexdigest()


def _tail_window_lines(fh, end: int):
    """The file's bytes from `fh` down to a provably-full last line.

    Called on a file opened for reading, positioned anywhere: the
    window grows (`start == 0` or a newline STRICTLY INSIDE the
    chunk) until the chunk's last non-blank line is guaranteed whole,
    so an oversized record (a fat `last_gate` output, or — post
    row-cap — a foreign or forged over-window line) can never be
    mis-digested as a partial line.

    Review-round fix: the chunk's TERMINAL newline proves only that
    the tail ENDS, not that its last line BEGAN inside the window —
    a line larger than `_TAIL_WINDOW` (which ranger itself can no
    longer write, `_MAX_ROW_BYTES` being half the window) previously
    returned a fragment as if it were the whole row. The growth loop
    is therefore `start == 0` or an INTERIOR newline, and it is
    bounded: `_TAIL_GROWTH` doubling ends the moment the window
    start hits 0, i.e. after log₂(file/window) steps at worst.
    """
    window = _TAIL_WINDOW
    while True:
        start = max(0, end - window)
        fh.seek(start)
        chunk = fh.read()
        # the last line is seen whole when the window start is 0 or a
        # newline falls strictly inside the chunk (a later line = a
        # whole tail); the terminal newline alone is NOT proof — the
        # line may have started before the window
        if start == 0 or b"\n" in chunk[:-1]:
            return chunk
        window *= _TAIL_GROWTH


def _tail_digest(path) -> str:
    """Digest of the log's LAST row to chain the next record onto.

    THE honest cheap answer to "what is the previous row?": read the
    file's own tail at append time — nothing cached, because one
    run_log is shared across agents, processes, par_map/async
    completions, and a per-agent digest cache would fork the chain.
    A missing/empty log chains onto the FROZEN `CHAIN_GENESIS`
    sentinel; an unreadable one REFUSES — a guessed predecessor
    would corrupt the chain, so the caller gets the honest error
    instead of a silently broken link.
    """
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            chunk = _tail_window_lines(fh, fh.tell())
    except FileNotFoundError:
        return CHAIN_GENESIS
    except OSError as exc:
        raise RangerError(
            f"run_log could not be read for chaining: {exc}") from None
    lines = [ln for ln in chunk.split(b"\n") if ln.strip()]
    return _line_digest(lines[-1]) if lines else CHAIN_GENESIS


def _load_rows(run_log):
    """The log's non-blank line bytes, `[]` when absent/empty, None
    when it exists on disk but cannot be read — three honest states
    `verify_chain` maps to three verdicts."""
    try:
        data = Path(run_log).read_bytes()
    except FileNotFoundError:
        return []                # never there: absence, not tampering
    except OSError:
        return None              # unreadable: the check itself failed
    return [ln for ln in data.split(b"\n") if ln.strip()]


def _links_onto(line: bytes, expected: str) -> bool:
    """True when a row parses as a chain record whose `prev` is the
    expected predecessor digest — the ONE mechanical link test."""
    try:
        rec = json.loads(line)
    except ValueError:
        return False
    return isinstance(rec, dict) and rec.get("prev") == expected


def verify_chain(run_log) -> dict:
    """Walk a run_log's hash chain and REPORT the first broken link.

    Caller-tooling ONLY (issue #75) — ranger never calls this (the
    log is evidence for the CALLER's audit tools; law 4); it NEVER
    raises on tamper, it reports the same truth-table shape as
    `until()`: {"ok": bool, "rows": n, "broken_at": idx-or-None},
    broken_at being the 0-based index of the first row that does not
    link onto its predecessor (unparsable/no/wrong prev), rows the
    count of non-blank lines.

    Defined honest results: a missing, empty or all-blank file is
    {"ok": True, "rows": 0, "broken_at": None} — absence of evidence
    is not evidence of tampering (a DELETED log is beyond any
    in-file chain's sight, the documented limit); an existing but
    unreadable file is {"ok": False, "rows": 0, "broken_at": None},
    the honest "cannot even read" verdict. The chain proves each row
    against its SUCCESSOR, so tampering the LAST row alone leaves a
    shorter, internally consistent chain — the one row beyond
    prev-only evidence (pinned by test as the documented boundary).
    """
    lines = _load_rows(run_log)
    if lines is None:
        return {"ok": False, "rows": 0, "broken_at": None}
    expected = CHAIN_GENESIS
    for i, line in enumerate(lines):
        if not _links_onto(line, expected):
            return {"ok": False, "rows": len(lines), "broken_at": i}
        expected = _line_digest(line)
    return {"ok": True, "rows": len(lines), "broken_at": None}


def target_digest(path) -> "str | None":
    """SHA-256 prefix (SHA_PREFIX chars) of ONE file's bytes, or None.

    The content digest the idempotent-effectful machinery records
    (issue #74: envelope/before/after) — the SAME prefix length and
    sha256 core as `digest_prefix`, so the run log carries one digest
    family, never a forked one (law 5). `None` is the honest-absence
    marker: there is no single readable target at digest time (the
    file is absent, deleted or unreadable) — never a fabricated
    digest, never a guess about the missing bytes.
    """
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()[:SHA_PREFIX]


def read_effect_records(run_log, label: str, envelope: str) -> "list[dict]":
    """Records matching (label, envelope_digest), oldest → newest.

    The ONE read-back seam of the audit log, used exclusively by the
    opt-in idempotent replay guard (issue #74): with that policy on,
    ranger reads its own run_log back to decide whether a retried
    effectful run's work already landed. This is the documented,
    policy-gated exception to "ranger never reads the log back" — the
    log is evidence, and the guard quotes it as evidence. An
    unparsable line is skipped, never fatal: the log is appender-synced
    but an outside writer may have crashed mid-line; protection degrades
    honestly to the records that DO parse. A missing/unreadable log is
    the same honest negative: no records, no protection.
    """
    try:
        lines = Path(run_log).read_text(encoding="utf-8",
                                        errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if (isinstance(rec, dict) and rec.get("label") == label
                and rec.get("envelope_digest") == envelope):
            out.append(rec)
    return out


def digest_fields(prep: dict) -> dict:
    """The effectful-label record fields; {} for every other label.

    Issue #74: records for EFFECTFUL labels (`do`, `edit`, `write`)
    carry the replay-guard evidence triple `envelope_digest` /
    `before_digest` / `after_digest` — the same sha256 prefix family
    as `prompt_sha` (one digest machinery, law 5), `after` digested
    by the record seam at the same post-run moment that stamps
    label/backend/model, never invented. A run with no effect
    identity (every `do()`: free-form work names no single target)
    records the documented limitation as three `None` absence
    markers — never a fabricated digest. Records for every other
    label keep today's exact key set: the gate lives HERE so the
    callers stay unconditional ({} updates nothing).
    """
    if prep["label"] not in _EFFECT_LABELS:
        return {}
    payload = prep.get("effect")
    target = payload and payload.get("target")
    envelope = payload and payload.get("envelope")
    before = payload and payload.get("before")
    after = target_digest(target) if target else None
    return {"envelope_digest": envelope, "before_digest": before,
            "after_digest": after}


def _clip_evidence(text: str) -> "tuple[str, bool]":
    """(text within `_EVIDENCE_CLIP_BYTES`, was-clipped) — the honest mark.

    The two caller-text fields a row can carry (`predicate`,
    `last_gate` output) are unbounded by nature, so rows need them
    bounded or the writer's row cap (see `_MAX_ROW_BYTES`) would turn
    a fat-but-legitimate outcome or gate output into a refused append.
    The clip is UTF-8-byte-honest (a truncated multi-byte char is
    dropped, never left half-written) and always MARKED: the returned
    text ends with `_EVIDENCE_CLIP_MARK` and the caller stamps a
    boolean key on the record — a clipped field is never silently
    presented as the full text. Digests stay over the FULL text at
    the record seams: the digest is the byte-exact evidence, and it
    must let the caller who DECLARED the text recompute and compare.
    """
    data = text.encode("utf-8", errors="replace")
    if len(data) <= _EVIDENCE_CLIP_BYTES:
        return text, False
    room = _EVIDENCE_CLIP_BYTES - len(_EVIDENCE_CLIP_MARK.encode("utf-8"))
    keep = data[:room].decode("utf-8", errors="ignore")
    return keep + _EVIDENCE_CLIP_MARK, True


def loop_outcome_record(loop_kind: str, ok: bool, iterations: int,
                        predicate: str,
                        budget_exhausted: bool = False) -> dict:
    """One loop-outcome record for a FINISHED bounded loop (issue #76).

    The declared definition-of-done lands in the audit trail: every
    COMPLETED until()/resolve()/fix() call — achieved in a round,
    exhausted-red, vacuous-green pre-check, zero-round budget; sync
    and async twins byte-identically — appends exactly one row
    carrying the caller's declared predicate TEXT plus its
    `digest_prefix` digest BESIDE the final verdict (`ok`) and the
    rounds count, so "what done was declared to mean" sits on the
    same line as "did it pass" and goalpost drift stays diffable
    months later. The predicate is the caller's own declared bar —
    a gate command (a sequence recorded as its documented
    `part1 && part2` semantics), a condition claim, or the frozen
    goal-fallback verdict sentence — never harvested prompt text,
    and run_log is opt-in; a digest alone could not show WHAT was
    declared, which is the entire point of #76. Shape mirrors the
    gate row's model-free honesty: backend/model stay None, a red
    verdict is a COMPLETED evaluation (status "ok"), and there is
    deliberately NO costs_delta — the loop spans many runs, each of
    which already recorded its own honest delta; a zero here would
    be a fabricated measurement.

    Row-cap honesty (review round after 0.12.0): the predicate can
    be arbitrarily long caller text, and a row larger than the
    writer's buffer is the one reachable torn-write hole — so an
    over-budget predicate is CLIPPED to `_EVIDENCE_CLIP_BYTES`, the
    row gains `predicate_clipped: true` and the clipped text ends
    with the frozen clip mark, so a reader can never mistake a
    head excerpt for the full bar. `predicate_digest` is computed
    over the FULL text before clipping — decided and defended: the
    digest is the only byte-exact evidence on the row, and the
    caller who declared the predicate recomputes it from THEIR full
    text; hashing the clipped head would make every clipped row fail
    their audit-compare. A clipped row therefore still lets a reader
    verify "this exact declared bar checked here" mechanically.
    """
    predicate_text, clipped = _clip_evidence(predicate)
    record = {
        "ts": utc_now_iso(),
        "label": "loop",
        "kind": loop_kind,
        "backend": None,
        "model": None,
        "status": "ok",
        "ok": bool(ok),
        "iterations": iterations,
        "predicate": predicate_text,
        "predicate_digest": digest_prefix(predicate),
    }
    if clipped:
        record["predicate_clipped"] = True
    if budget_exhausted:
        record["budget_exhausted"] = True
    return record


def run_record(agent, prep: dict, status: str,
               error: "str | None" = None) -> "dict | None":
    """One honest audit record for an agent run; None when off.

    The record digests the rendered prompt (char count + SHA-256
    prefix — never the text), names the backend/model and carries
    the per-run costs delta from the agent's own ledger; `last_gate`
    rides along when a gate verdict exists at record time (loop
    rounds), and an error run names its exception class instead of
    guessing a status. Effectful labels additionally carry the
    issue-#74 digest triple — see `digest_fields` right above. The
    append seam stamps the #75 hash-chain field `prev` onto the row
    at write time — the record dict itself stays chain-free.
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
        "costs_delta": costs_delta(prep["costs_before"], agent._costs),
    }
    record.update(digest_fields(prep))
    if error is not None:
        record["error"] = error
    gate_ev = getattr(agent, "_gate_last", None)
    if gate_ev is not None:
        # row-cap honesty: gate CLI output is unbounded caller-side
        # text (a fat failing-suite tail is the reachable case), so
        # the recorded excerpt is clipped with the honest mark —
        # `self._gate_last` itself stays FULL (until()'s retry prompt
        # and the caller's evidence dict keep today's text); only the
        # ROW is bounded. Unclipped outputs keep today's exact shape.
        out, clipped = _clip_evidence(gate_ev[1])
        record["last_gate"] = {"ok": gate_ev[0], "output": out}
        if clipped:
            record["last_gate"]["clipped"] = True
    return record


def log_run_ok(agent, prep: dict) -> None:
    """append_run_log for a COMPLETED run — refusals propagate.

    A run_log whose parent directory is missing fails the run here
    (law 5): the append is the completion seam itself, so a refused
    record means a refused run — never a silent skip.
    """
    record = run_record(agent, prep, "ok")
    if record is not None:
        append_run_log(prep["o"]["run_log"], record)


def log_run_error(agent, prep: dict, exc: BaseException) -> None:
    """Best-effort error record for a refused/errored run.

    The original exception keeps traveling untouched: a broken
    run_log must never mask why the run actually failed.
    """
    record = run_record(agent, prep, "error", type(exc).__name__)
    if record is not None:
        append_run_log_best_effort(prep["o"]["run_log"], record)


def costs_delta(before: dict, after: dict) -> dict:
    """Per-run ledger delta: after minus before, the agent.costs shape.

    tokens_* stay `None` until a backend first reports them; once a
    number exists the delta is the honest difference (None before, 5
    after → 5). wall_s rounds to the ledger's own 2 decimals.
    """
    delta = {k: after[k] - before[k] for k in _DELTA_INT_KEYS}

    def _tok(key: str):
        b, a = before[key], after[key]
        if b is None and a is None:
            return None
        return (a or 0) - (b or 0)

    delta["tokens_in"] = _tok("tokens_in")
    delta["tokens_out"] = _tok("tokens_out")
    delta["wall_s"] = round(after["wall_s"] - before["wall_s"], 2)
    return delta


def _chained_append(path: Path, record: dict) -> None:
    """The ONE mechanical append: stamp `prev` from the tail, write.

    Under the module's in-process mutex (`_CHAIN_LOCK`) so the
    read-tail + append pair is atomic for THIS process's threads —
    par_map/async completions can never both chain onto the same
    predecessor. Row cap: the serialized UTF-8 line (newline
    included) is checked against the FROZEN `_MAX_ROW_BYTES` BEFORE
    any byte is written — an over-cap row REFUSES here (the strict
    seams raise it to the caller; the best-effort seams catch and
    log it), because an over-cap row could straddle two write(2)
    calls and leave a torn record a crashed process would otherwise
    only ever be detectable, never preventable. See
    `append_run_log` for the full contract.
    """
    with _CHAIN_LOCK:
        record["prev"] = _tail_digest(path)
        line = json.dumps(record, ensure_ascii=False) + "\n"
        payload = line.encode("utf-8")
        if len(payload) > _MAX_ROW_BYTES:
            raise RangerError(
                f"run_log row is {len(payload)} UTF-8 bytes, over the "
                f"frozen {_MAX_ROW_BYTES}-byte row cap — refusing to "
                "write a row that could tear across buffered writes; "
                "clip the row's unbounded text fields"
            )
        try:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
        except FileNotFoundError:
            raise RangerError(
                f"run_log directory does not exist: {path.parent} — refusing "
                f"to create it; create the directory first"
            ) from None
        except OSError as exc:
            raise RangerError(
                f"run_log could not be written: {exc}") from None


def append_run_log(run_log, record: dict) -> None:
    """Append ONE JSONL record with OS-level append semantics.

    Open in "a" mode, one single write of the record line, flush +
    fsync, close. Honest atomicity claim (trued after the 0.12.0
    review): rows are CLAMPED to the FROZEN `_MAX_ROW_BYTES` before
    any byte is written, so the encoded row plus its newline fits ONE
    buffered write — within the cap, the single write + fsync keeps
    concurrent agents appending to one shared file line-atomic and a
    crashed process cannot tear a record. An over-cap row REFUSES
    here (strict seams raise; best-effort seams skip and log why) —
    a row that would not fit one write could tear, and refusing is
    the only honest alternative to a detectable-later torn tail. The
    same cap keeps `_tail_window_lines` from pathological growth:
    `_MAX_ROW_BYTES` is half `_TAIL_WINDOW`, so every compliant row
    fits the tail reader's first window without any widening loop.

    Chain choreography (issue #75): the previous row's digest is
    read from the file's tail and stamped into the record as `prev`
    (see `_tail_digest`), so every writer path — strict completions,
    best-effort error/retry records, gate records — chains EXACTLY
    alike. Concurrency, honestly: the tail is re-read per append,
    never cached; one process's mutex covers its par_map/async
    completions, but a second PROCESS racing the tail read can only
    produce one broken LINK at the raced row — which is precisely
    what `verify_chain` exists to detect (and it reports any residual
    anomaly, including a torn tail from a foreign writer). A
    best-effort append that FAILS — including a refused over-cap row
    — simply never lands; the next strict append re-reads the tail,
    so there is no silent permanent gap.

    Refusal contract (documented decision): the first append to a path
    whose PARENT DIRECTORY does not exist raises RangerError — ranger
    never creates parent directories for the log (a typo'd path must
    not silently sprout directories). Create the directory first.
    """
    _chained_append(Path(run_log), record)


def append_run_log_best_effort(run_log, record: dict) -> None:
    """append_run_log that NEVER disturbs the exception being handled.

    Error-path records ride along with a run that is already failing:
    a broken log must not mask the original error (law 5).
    """
    try:
        append_run_log(run_log, record)
    except RangerError as exc:
        _LOG.warning("run_log record could not be written: %s", exc)
