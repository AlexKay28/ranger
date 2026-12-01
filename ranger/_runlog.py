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
from datetime import datetime, timezone
from pathlib import Path

from ._util import _LOG, RangerError
from ._contracts import _EFFECT_LABELS

#: hex chars of the SHA-256 prefix recorded per prompt — enough to
#: identify and match runs, never enough to reconstruct their contents
SHA_PREFIX = 16

#: the ledger keys every costs_delta carries (the agent.costs shape)
_DELTA_INT_KEYS = ("calls", "chars_in", "chars_out")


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


def run_record(agent, prep: dict, status: str,
               error: "str | None" = None) -> "dict | None":
    """One honest audit record for an agent run; None when off.

    The record digests the rendered prompt (char count + SHA-256
    prefix — never the text), names the backend/model and carries
    the per-run costs delta from the agent's own ledger; `last_gate`
    rides along when a gate verdict exists at record time (loop
    rounds), and an error run names its exception class instead of
    guessing a status. Effectful labels additionally carry the
    issue-#74 digest triple — see `digest_fields` right above.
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


def append_run_log(run_log, record: dict) -> None:
    """Append ONE JSONL record with OS-level append semantics.

    Open in "a" mode, one single write of the record line, flush +
    fsync, close — concurrent agents appending to one shared file stay
    line-atomic, and a crashed process cannot leave a torn record.

    Refusal contract (documented decision): the first append to a path
    whose PARENT DIRECTORY does not exist raises RangerError — ranger
    never creates parent directories for the log (a typo'd path must
    not silently sprout directories). Create the directory first.
    """
    path = Path(run_log)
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
        raise RangerError(f"run_log could not be written: {exc}") from None


def append_run_log_best_effort(run_log, record: dict) -> None:
    """append_run_log that NEVER disturbs the exception being handled.

    Error-path records ride along with a run that is already failing:
    a broken log must not mask the original error (law 5).
    """
    try:
        append_run_log(run_log, record)
    except RangerError as exc:
        _LOG.warning("run_log record could not be written: %s", exc)
