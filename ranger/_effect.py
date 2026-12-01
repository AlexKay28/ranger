"""Issue #74: the idempotent-effectful replay machinery.

Effectful commands (write/edit/transform) were at-least-once: a
timeout-classified retry hits exactly the runs most likely to have
already done their work — the child wrote the file, the transport
died before the verdict — and the re-spawn re-applied the side
effect over work that had landed. Backoff (#60/#72) made retries
less frequent, not safe.

This module holds the pure machinery the ONE engine hook
(`EngineMixin._effect_replay_check`, shared by both retry ladders,
running after the backoff and BEFORE each re-spawn) deploys when the
`idempotent_effectful` policy is on: the ONE effect-identity factory
the write/edit spec seams use (`effect_payload`), the arming gate,
the per-call bool validator, and the mechanical replay verdict —
plus its two honest outcomes: already-applied (skip the re-spawn,
report the marker) and the loud double-apply refusal. The evidence
triple on the records and the append seams live in `_runlog` (one
digest family, one writer module). The STORE is the run_log
(see `_runlog`) — no sidecar file; without a run_log there is no
protection, honestly.

Law 2 all through: every verdict is a mechanically verified state
(current target bytes vs recorded digests), never model opinion, and
absence is always recorded as the honest `None` marker, never faked.
"""
from __future__ import annotations

from ._util import RangerError
from ._contracts import _EFFECT_OV_KEY
from ._runlog import (append_run_log, append_run_log_best_effort,
                      digest_prefix, read_effect_records, run_record,
                      target_digest)

#: the replay guard's completion mark — the answer text of an
#: already-applied no-op starts with this exact prefix, so callers
#: (and tests) can recognize the verdict mechanically.
ALREADY_APPLIED_MARK = "[ranger already-applied]"


class _EffectAlreadyApplied(RangerError):
    """INTERNAL replay-guard signal — callers never catch it by name.

    Raised only by `replay_verdict` when the failed attempt's recorded
    after-digest matches the target's current bytes and differs from
    the pre-run baseline: the work already landed, so the re-spawn is
    skipped and the run completes as an honest no-op (the message IS
    the returned report). Subclassing RangerError is shape only: both
    `_run` seams intercept it before their generic RangerError handler.
    """

    def __init__(self, label: str, target: str, after: str):
        self.label = label
        self.target = target
        self.after = after
        super().__init__(self.to_report())

    def to_report(self) -> str:
        """The already-applied answer — one honest text, both uses.

        The same string is the exception message and the returned
        report: the transports hand it back verbatim, so the caller's
        `report` is the evidence trail's own wording.
        """
        mark = ALREADY_APPLIED_MARK
        head = f"{mark}{self.label}(): replay guard skipped the re-spawn"
        tail = (f"— target {self.target} already carries the recorded "
                f"result of the failed attempt (after-digest "
                f"{self.after}); the earlier attempt's work IS the "
                "applied effect.")
        return f"{head} {tail}"


def effect_payload(label: str, target, prompt: str,
                   before: "str | None", dry_run) -> dict:
    """The effect identity one write/edit spec seam registers.

    `envelope` reuses the ONE runlog digest machinery (law 5) over the
    frozen prompt plus the resolved target identity — the stable
    identity of "this exact effect against this exact file". `before`
    is the content digest at spec time, or the honest absence marker
    `None` when nothing existed at the target path yet (a generated
    write). `dry_run` marks read-only plan runs: they never apply
    effects, so the replay guard is honestly inert for them.
    """
    return {
        "label": label,
        "target": str(target),
        "envelope": digest_prefix(f"{prompt}\x00{target}"),
        "before": before,
        "dry_run": dry_run,
    }


def armed(o: dict, payload: "dict | None") -> bool:
    """True when the replay guard acts; the full honesty list otherwise.

    The policy must be on AND a run_log must be active (the log IS
    the store) AND the run must carry an effect identity from a spec
    seam (`edit`/`write` — a `do()`/loop round carries none) that is
    not a dry read-only plan. Everything else — policy off, no log,
    `do()`, dry_run — is today's behavior, byte-identical.
    """
    policy = bool(o.get("idempotent_effectful")) and o["run_log"] is not None
    return (policy and payload is not None
            and not payload.get("dry_run"))


def _prior_after(run_log, label: str, payload: dict) -> "str | None":
    """The latest matching record's after-digest, or None.

    Matches (label, envelope) AND the same pre-run baseline
    (`before_digest`) — the identity of "this effect onto these
    starting bytes" — so an older record of a DELIBERATE second
    identical application (a fresh baseline) never masquerades as
    this attempt's evidence. Unparsable log lines are skipped by the
    read-back seam; a record with no readable after never counts.
    """
    prior = None
    for rec in read_effect_records(run_log, label, payload["envelope"]):
        same_baseline = rec.get("before_digest") == payload["before"]
        has_after = rec.get("after_digest") is not None
        if same_baseline and has_after:
            prior = rec["after_digest"]
    return prior


def payload_for(ov: dict, label: str) -> "dict | None":
    """The effect identity for THIS run, or None — race-free.

    `ov[_EFFECT_OV_KEY]` is written by the write/edit spec seams
    before the run, matching on the SAME call's label (an instance
    attribute would race under par_map/async twins; the per-call
    transport dict cannot). A payload whose label does not match
    this run's is ignored: only the seam that built it arms it.
    """
    payload = ov.get(_EFFECT_OV_KEY)
    if isinstance(payload, dict) and payload.get("label") == label:
        return payload
    return None


def validate_idempotent_effectful(idempotent_effectful) -> None:
    """idempotent_effectful: None/False (off) or True — refuse the rest.

    Issue #74's opt-in replay guard for effectful commands, same
    bool-policy shape as the engine's `_validate_evidence` /
    `_validate_lean_env`: ONE check at the shared options seam covers
    per-call, with_config policy and the class default — a truthy
    string like idempotent_effectful="yes" refuses early, never
    silently coerced to True.
    """
    if idempotent_effectful is None:
        return
    if not isinstance(idempotent_effectful, bool):
        raise ValueError(
            f"idempotent_effectful must be a bool, got "
            f"{idempotent_effectful!r}")


def record_attempt(agent, prep: dict, exc: BaseException) -> None:
    """The engine hook's BODY — record then decide (issue #74).

    `EngineMixin._effect_replay_check` (the ONE hook, shared by both
    retry ladders — this its body) runs after the backoff, BEFORE the
    re-spawn, once per retry attempt. Unarmed ends in one line.
    Armed: append the failed attempt's best-effort "retry" record
    (`_runlog.run_record`, digests captured at this post-failure
    moment — the issue's case: the child wrote the file, then the
    transport died), then `replay_verdict` decides.
    """
    o, payload = prep["o"], prep.get("effect")
    if not armed(o, payload):
        return
    record = run_record(agent, prep, "retry", type(exc).__name__)
    if record is not None:
        append_run_log_best_effort(o["run_log"], record)
    replay_verdict(payload, o["run_log"], prep["label"])


def noop_completion(agent, prep: dict) -> None:
    """The already-applied completion record (issue #74).

    Same strict completion contract as `_runlog.log_run_ok`: with a
    run_log active a missing parent directory fails the call, never a
    silent skip — the audit trail must show the run completed (as a
    no-op), `already_applied` marking which replay path completed it.
    """
    record = run_record(agent, prep, "ok")
    if record is not None:
        record["already_applied"] = True
        append_run_log(prep["o"]["run_log"], record)


def replay_verdict(payload: dict, run_log, label: str) -> None:
    """Decide the retry mechanically — raise, or return to respawn.

    Called by the ONE engine hook after the failed attempt's record
    is on disk. Verdicts, all mechanical (law 2):
      - current target bytes == recorded after, and after differs
        from the pre-run baseline: the work already landed →
        `_EffectAlreadyApplied` (the re-spawn is skipped);
      - current == recorded after == baseline: nothing landed →
        return, the ordinary respawn (today's behavior);
      - current differs from the recorded after: the target changed
        between the failed attempt and the retry —externally reverted
        or edited — → a LOUD RangerError refusing the double-apply,
        never a silent re-edit onto changed work.

    An absent/unreadable target hands honesty back to the command
    postchecks (they refuse a missing target loudly today): return.
    """
    after = _prior_after(run_log, label, payload)
    if after is None:
        return          # no evidence → no protection → today's behavior
    current = target_digest(payload["target"])
    if current is None:
        return          # target gone/unreadable: postchecks refuse honestly
    if current == after:
        if after != payload["before"]:
            raise _EffectAlreadyApplied(label, payload["target"], after)
        return          # recorded state is just the baseline: respawn
    detail = (f"recorded after-digest {after} of this same envelope, "
              f"now {current}")
    raise RangerError(
        f"idempotent_effectful replay guard refused to re-spawn {label}(): "
        f"target {payload['target']} changed between the failed attempt "
        f"and the retry ({detail}) — re-applying onto externally changed "
        f"work is a double-apply, never a silent re-edit."
    )
