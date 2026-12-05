"""The issue-#72 adoption recipe: infra vs. substantive at wave scale.

    python infra_resilience.py

THE PROBLEM THIS RECIPE SOLVES. A growth-wave-style caller (grow.py's
shape: a loop of build -> review -> verify over many goals) meets two
very different failure kinds in the wild:

  INFRA — the transport's fault, never the content's: capacity
          crashes (SIGABRT exit -6, "EAGAIN"), provider socket resets
          ("ECONNRESET: ... closed unexpectedly"), timeouts, and the
          caller-side twins: malformed review-verdict JSON and a
          failed deliverable verify (the REVIEW died, not the work).
  SUBSTANTIVE — the content itself was judged and rejected (the
          reviewer answered with a clean REJECT verdict).

Conflating them destroys a wave: infra storms burn the skip budget
(healthy goals get skipped), and substantive rejects get retried into
the same wall forever. The fix pattern, on top of TODAY's library:

  1. classify every raised exception ONE way per attempt — via
     `ranger.is_infra_failure(exc)` for everything the library raises
     (it answers True for `RangerHarnessError.capacity` /
     `.transport`, `RangerTimeout`, and `RangerCapacityError` — see
     its docstring), plus CALLER-side rules for failures the library
     cannot classify (malformed review JSON, failed verify are infra
     OF THE REVIEW STEP);
  2. infra attempts never consume the substantive-reject budget —
     re-run the step after an escalating wait (mirroring ranger's own
     documented 2.0 -> 8.0 -> 30.0 s schedule — docs/API.md "Errors");
  3. skip a goal only after 2 CONSECUTIVE SUBSTANTIVE rejects (the
     issue-#72 safety rule: only a judged verdict may spend budget);
  4. on final abort print ONE machine-readable marker line —
     {"status": "abort", "class": "infra"|"substantive", ...} — so the
     fleet's supervisor script can route it without parsing prose.

Runnable OFFLINE: no harness CLI, no API key. The "agent" is a fake
ask-with-catch harness scripted to throw the EXACT exception classes
from the issue-#72 field evidence — so the resilience machinery is
demonstrable end to end in seconds. Swap `FakeWaveHarness` for your
real `ranger.Ranger` calls and the pattern is production-shaped.
"""

import json
import time

import ranger
from ranger import RangerError, RangerHarnessError, RangerTimeout


class VerifyFailed(Exception):
    """Caller-side infra: the deliverable's verify step itself broke.

    Semantically distinct from a substantive reject on purpose: a
    failed VERDICT-COLLECTION step (malformed review JSON) or a failed
    DELIVERABLE VERIFY (issue #72 class 6: an S3 hash-mismatch, an
    empty remote object) is never a verdict about the work — retry the
    verify step, never spend the goal's reject budget."""


# Escalating wait between a goal's infra-classified attempts. MIRRORS
# the fixed schedule ranger's own transport sleeps on infra failures
# (2.0 -> 8.0 -> 30.0 s, docs/API.md "Errors"; `CAPACITY_BACKOFF_S`).
# Do not invent a second schedule: one seam, one pacing contract —
# the caller and the library it calls should never disagree.
INFRA_BACKOFF_S = (2.0, 8.0, 30.0)

# the issue-#72 safety rule: skip a goal only when the content itself
# was judged and rejected this many times IN A ROW (infra attempts
# never enter this budget)
SUBSTANTIVE_REJECTS_TO_SKIP = 2

# a goal's infra patience: after this many infra-classified attempts
# the goal ABORTS with the machine-readable infra marker (the pace
# gives pressure time to drain; an endless wall is an honest stop)
MAX_INFRA_ATTEMPTS = 6

# the abort marker's class labels (the single-line JSON a supervisor
# routes on): {"status": "abort", "class": <one of these>}
INFRA_RETRYABLE_CLASS = "infra"
SUBSTANTIVE_REJECT_CLASS = "substantive"

# exit codes from the issue-#72 field evidence: -6 = SIGABRT (the
# Bun/JSC allocation abort), 1 = the CLI's generic fatal exit
EXIT_SIGABRT = -6
EXIT_FATAL = 1

# how much of a flattened failure message one demo line shows
MAX_SNIPPET_CHARS = 70

# the demo scales the real-second schedule down so this script runs
# in seconds. Production: DEMO_WAIT_SCALE = 1.0 (the schedule is
# the point — the waits are what make the wave survive pressure).
DEMO_WAIT_SCALE = 0.01

# tri-state labels, build_wave-style — one word a supervisor greps for
DELIVERED = "delivered"
INFRA_RETRYABLE = "infra_retryable"
SUBSTANTIVE_REJECT = "substantive_reject"

# run_goal's terminal outcomes: DELIVERED (the reviewer approved) or
# one of the two honest stops — run_wave buckets the stops like a
# fleet report would
INFRA_ABORTED = "infra_abort"
SUBSTANTIVE_STOPPED = "substantive_skip"

# the loop's only non-terminal verdict: try this goal again
RETRY = "retry"


def make_harness_error(stderr: str, returncode: int,
                       transport: bool = False, capacity: bool = False
                       ) -> RangerHarnessError:
    """Build a RangerHarnessError carrying the machine flags.

    In real code these arrive from the transport ALREADY classified
    (ranger's `_run_failed` factory reads stderr for the frozen marker
    tuples); the fake harness sets the same machine attributes the
    factory would, so the recipe exercises the real predicate."""
    exc = RangerHarnessError(
        f"opencode run failed (exit {returncode}):\n{stderr.strip()}")
    exc.capacity = capacity
    exc.transport = transport
    return exc


# the issue-#72 field classes, verbatim evidence shapes
def sigabrt_crash():
    """Class 1: a Bun/JSC allocation abort under a memcg limit."""
    return make_harness_error(
        "bun build aborted\nBun v1.4.4", EXIT_SIGABRT, capacity=True)


def eagain_thread_crash():
    """Class 2: thread/resource exhaustion starting the HTTP client."""
    return make_harness_error(
        "error: Failed to start HTTP Client thread: EAGAIN",
        EXIT_FATAL, capacity=True)


def econnreset_crash():
    """Class 3: the model provider reset the socket mid-stream."""
    return make_harness_error(
        "Error: Transport: ECONNRESET: The socket connection was "
        "closed unexpectedly", EXIT_FATAL, transport=True)


def parse_review(raw: str) -> str:
    """Parse one review verdict: `"APPROVE"` | `"REJECT"`, or infra.

    Issue #72 class 5: a review step answers JSON —
    {"verdict": "APPROVE"|"REJECT", ...}. MALFORMED JSON (or a drifted
    schema) is INFRA of the REVIEW step — a failed verdict-collection
    is never a verdict about the deliverable — so it raises
    `VerifyFailed` for the wave's infra path. The library cannot
    classify this (it never sees the caller's schema), so the recipe
    owns the rule and applies it right next to
    `ranger.is_infra_failure()`."""
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VerifyFailed(f"malformed review verdict: {raw!r}") from exc
    if not (isinstance(parsed, dict)
            and parsed.get("verdict") in ("APPROVE", "REJECT")):
        raise VerifyFailed(f"review verdict schema drifted: {raw!r}")
    return parsed["verdict"]


class FakeWaveHarness:
    """A scripted ask-with-catch harness: pops one outcome per call.

    Each outcome is either a string answer or an exception instance
    to raise — the classes come pre-built from the field evidence, so
    `ranger.is_infra_failure()` sees exactly what a real transport
    would raise."""

    def __init__(self, ask_outcomes, review_outcomes):
        self._asks = list(ask_outcomes)
        self._reviews = list(review_outcomes)

    def build(self, goal: str) -> str:
        outcome = self._asks.pop(0) if self._asks else "a small fix"
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def review(self, deliverable: str) -> str:
        outcome = self._reviews.pop(0) if self._reviews else \
            '{"verdict": "APPROVE"}'
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def classify(exc: BaseException) -> str:
    """One classification per raised exception — the wave's ONLY fork.

    Library-raised infra goes through `ranger.is_infra_failure()`
    (capacity, transport-reset, timeout — and the measured-full
    `RangerCapacityError`, which the LIBRARY refuses to retry but the
    caller must still pace as shed-load, never a reject). Caller-side
    infra (malformed review JSON, failed verify) is classified HERE,
    beside the predicate — never guessed inside the library."""
    if isinstance(exc, VerifyFailed):
        return INFRA_RETRYABLE
    if isinstance(exc, RangerError):
        return (INFRA_RETRYABLE if ranger.is_infra_failure(exc)
                else SUBSTANTIVE_REJECT)
    # unreachable from run_goal — its except is deliberately narrowed
    # to (RangerError, VerifyFailed), so the caller's own bugs crash
    # LOUD instead of being laundered as retriable/substantive; the
    # defensive default keeps classify total for direct callers
    return SUBSTANTIVE_REJECT


def _report_failure(kind: str, exc: BaseException) -> None:
    """One failure line: classification, class name, flattened snippet."""
    snippet = ' '.join(str(exc).split())[:MAX_SNIPPET_CHARS]
    print(f"    {kind}: {type(exc).__name__}: {snippet}")


def _sleep_backoff(infra_attempts: int) -> None:
    """Per-attempt escalating wait, mirroring the documented library
    schedule (INFRA_BACKOFF_S) scaled for the offline demo."""
    pause = INFRA_BACKOFF_S[
        min(infra_attempts - 1, len(INFRA_BACKOFF_S) - 1)]
    time.sleep(pause * DEMO_WAIT_SCALE)


def _on_failure(goal: str, exc: BaseException, state: dict) -> str:
    """Classify ONE failed attempt; pace infra, spend substantive budget.

    Returns RETRY when the goal gets another attempt, or its terminal
    abort label with the machine-readable marker already printed."""
    kind = classify(exc)
    _report_failure(kind, exc)
    if kind == INFRA_RETRYABLE:
        state["infra"] += 1
        if state["infra"] > MAX_INFRA_ATTEMPTS:
            abort_marker(INFRA_RETRYABLE_CLASS, goal)
            return INFRA_ABORTED
        # infra attempts never consume the substantive-reject budget
        _sleep_backoff(state["infra"])
        return RETRY
    # SUBSTANTIVE: only a judged verdict spends budget — the
    # issue-#72 safety rule (infra never enters it)
    state["rejects"] += 1
    if state["rejects"] >= SUBSTANTIVE_REJECTS_TO_SKIP:
        abort_marker(SUBSTANTIVE_REJECT_CLASS, goal)
        return SUBSTANTIVE_STOPPED
    return RETRY


def _on_verdict(goal: str, deliverable: str, verdict: str,
                state: dict) -> str:
    """A clean review verdict: APPROVE delivers, REJECT spends budget.

    The reviewer judged the content — a clean substantive reject —
    so only here (never on infra) may the skip budget be spent."""
    if verdict != "REJECT":
        print(f"    {DELIVERED}: {deliverable}")
        return DELIVERED
    print(f"    {SUBSTANTIVE_REJECT}: reviewer REJECT")
    state["rejects"] += 1
    if state["rejects"] >= SUBSTANTIVE_REJECTS_TO_SKIP:
        abort_marker(SUBSTANTIVE_REJECT_CLASS, goal)
        return SUBSTANTIVE_STOPPED
    return RETRY


def run_goal(harness: FakeWaveHarness, goal: str) -> str:
    """One goal: build -> review to a terminal tri-state outcome.

    Every raised attempt is classified ONE way per attempt — via
    `ranger.is_infra_failure()` for library errors, `VerifyFailed`
    for caller-side review/verify breakage — and anything else is a
    CALLER BUG that propagates and crashes loud, never laundered as a
    retry. Returns DELIVERED, INFRA_ABORTED or SUBSTANTIVE_STOPPED."""
    state = {"rejects": 0, "infra": 0}
    print(f"  goal: {goal}")
    while True:
        try:
            deliverable = harness.build(goal)
            verdict = parse_review(harness.review(deliverable))
        except (RangerError, VerifyFailed) as exc:
            outcome = _on_failure(goal, exc, state)
        else:
            outcome = _on_verdict(goal, deliverable, verdict, state)
        if outcome is not RETRY:
            return outcome


def run_wave(harness: FakeWaveHarness, goals: list) -> dict:
    """Every goal to its terminal outcome, then the fleet report.

    A goal stops in exactly two terminal ways, each printing ONE
    machine-readable marker line: class "infra" (pressure outlasted
    the pace) or "substantive" (the content itself was judged and
    rejected twice in a row)."""
    delivered, stopped = [], []
    for goal in goals:
        outcome = run_goal(harness, goal)
        if outcome == DELIVERED:
            delivered.append(goal)
        else:
            stopped.append(goal)
    return {"delivered": delivered, "stopped": stopped}


def abort_marker(reason_class: str, goal: str) -> None:
    """The issue-#72 machine-readable abort story: ONE JSON line.

    A supervisor script splits the wave's stdout on newlines and
    routes on `"class"` without parsing prose: `infra` (sleep, relaunch
    the goal when pressure drains) vs `substantive` (page a human —
    the content itself was rejected). Same shape a fleet supervisor
    would emit for a whole-wave abort."""
    print(json.dumps({"status": "abort", "class": reason_class,
                      "goal": goal}))


def main() -> None:
    # three goals replay the issue-#72 field evidence:
    #   "fix the flaky upload test" — a 4-crash infra storm (the
    #       verbatim classes: ECONNRESET, SIGABRT Bun abort,
    #       EAGAIN http-thread, a 900s timeout), then it delivers;
    #   "the impossible report" — clean substantive REJECTs: stops
    #       after 2 consecutive (the skip-budget safety rule);
    #   "shore the fleet" — pressure never drains: the escalating
    #       schedule runs out of patience and the goal ABORTS infra.
    storm = [econnreset_crash(), sigabrt_crash(), eagain_thread_crash(),
             RangerTimeout("opencode run timed out after 900s")]
    harness = FakeWaveHarness(
        ask_outcomes=[*storm, "the smallest green fix",
                      "a draft", "a draft", "a draft",
                      *[econnreset_crash() for _ in range(
                          MAX_INFRA_ATTEMPTS + 2)]],
        review_outcomes=[
            '{"verdict": "APPROVE"}',                       # goal 1
            '{"verdict" broken json tail',                  # goal 2: infra
            '{"verdict": "REJECT", "why": "claims unbacked"}',
            '{"verdict": "REJECT", "why": "still unbacked"}',
        ],
    )
    print("issue-#72 resiliency recipe: a small wave, infra storms included")
    report = run_wave(harness, ["fix the flaky upload test",
                                "the impossible report",
                                "shore the fleet"])
    print(f"wave report: {json.dumps(report)}")
    print('each abort marker above is ONE machine-readable line — '
          'route on {"status", "class"}: infra sleeps, substantive '
          "pages a human")


if __name__ == "__main__":
    main()
