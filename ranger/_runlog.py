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

Law 4: ranger never reads the log back — it is evidence for the
CALLER's tools, not hidden runtime state. Law 5: the value is validated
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
