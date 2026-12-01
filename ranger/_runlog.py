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
inside the library (law 4 holds).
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
    window grows (`start == 0` or a newline inside the chunk) until
    the chunk's last non-blank line is guaranteed whole, so an
    oversized record (a fat `last_gate` output) can never be
    mis-digested as a partial line.
    """
    window = _TAIL_WINDOW
    while True:
        start = max(0, end - window)
        fh.seek(start)
        chunk = fh.read()
        # the last line is seen whole when the window start is 0 or a
        # newline falls inside the chunk (a later line = whole tail)
        if start == 0 or b"\n" in chunk:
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
    """
    record = {
        "ts": utc_now_iso(),
        "label": "loop",
        "kind": loop_kind,
        "backend": None,
        "model": None,
        "status": "ok",
        "ok": bool(ok),
        "iterations": iterations,
        "predicate": predicate,
        "predicate_digest": digest_prefix(predicate),
    }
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
        record["last_gate"] = {"ok": gate_ev[0], "output": gate_ev[1]}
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
    predecessor. See `append_run_log` for the full contract.
    """
    with _CHAIN_LOCK:
        record["prev"] = _tail_digest(path)
        line = json.dumps(record, ensure_ascii=False) + "\n"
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
    fsync, close — concurrent agents appending to one shared file stay
    line-atomic, and a crashed process cannot leave a torn record.

    Chain choreography (issue #75): the previous row's digest is
    read from the file's tail and stamped into the record as `prev`
    (see `_tail_digest`), so every writer path — strict completions,
    best-effort error/retry records, gate records — chains EXACTLY
    alike. Concurrency, honestly: the tail is re-read per append,
    never cached; one process's mutex covers its par_map/async
    completions, but a second PROCESS racing the tail read can only
    produce one broken LINK at the raced row — which is precisely
    what `verify_chain` exists to detect. A best-effort append that
    FAILS simply never lands; the next strict append re-reads the
    tail — no silent permanent gap.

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
