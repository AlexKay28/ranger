"""Issue #92: programmable, bounded verification steps over Ranger.

`Step` and `Harness` are a CALLER-SIDE layered protocol — plain Python
objects composed over the existing Ranger loop API, never a second
engine. A step names one goal (`instruction`), one MECHANICAL check
(`gate` — a zero-argument callable) and a hard per-step budget
(`max_iter` goal calls); a harness is an ordered tuple of steps with
one execution contract:

  1. VALIDATE the whole definition before execution — `Step`
     refuses bad types, an empty name or a negative budget at
     construction, `Harness` refuses duplicates, so a malformed plan
     never costs a spawn;
  2. run each step's gate FIRST — a green gate passes the step at
     ZERO agent calls (the until() vacuous-green rule, per step);
  3. on a red gate, pass its exit code and output to the agent as
     UNTRUSTED evidence (the board's NOT-verified philosophy: gate
     text is a claim to answer, never a fact to copy) in ONE
     memory-free goal call with retries disabled (`memory=False`,
     `session=None`, `retries=0` — a judge's purity, a step goal's
     shape);
  4. RE-CHECK the gate after every attempt, feeding the latest
     gate output to the next attempt when the budget allows;
  5. stop on the FIRST exhausted step — including a zero-budget step
     (`max_iter=0` means gate-only) — and mark every downstream step
     `skipped`, so nothing runs past an unmet bar;
  6. propagate exceptions: a gate that raises or an agent run that
     fails surfaces to the caller, never a guessed status.

`plan()` is JSON-safe by construction (dicts/lists/strs/ints only):
the ordered steps plus the maximum total goal calls
(`sum(max_iter)`), priced BEFORE any run decides to pay it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from ._util import _RUN_KEYS

#: the three run keys the harness PINS on every goal call: a step's
#: goal call is memory-free (no recall block colors it), session-free
#: and single-shot (no transport retries) — the contract the issue
#: names, so a caller passing any of the three is refused before a
#: spawn rather than silently overridden.
_FORCED_KEYS = ("memory", "session", "retries")

#: step statuses, one word each (grep-friendly, like the tri-state
#: labels): passed = green pre-gate (0 calls) · achieved = green after
#: attempts · exhausted = budget out, gate still red · skipped = an
#: upstream step never let it run.
_PASSED = "passed"
_ACHIEVED = "achieved"
_EXHAUSTED = "exhausted"
_SKIPPED = "skipped"


def _check_name(name) -> str:
    """Validate one step name: non-empty str, returned stripped."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(
            f"step name must be a non-empty str, got {name!r}")
    return name.strip()


def _check_max_iter(max_iter) -> int:
    """Validate one step budget: a real int >= 0, bools refused —
    the SAME guard shape the bounded loops use (`True` is never a
    1-call budget); 0 is a valid gate-only step."""
    if (not isinstance(max_iter, int) or isinstance(max_iter, bool)
            or max_iter < 0):
        raise ValueError(
            f"max_iter must be an int >= 0, got {max_iter!r}")
    return max_iter


def gate_evidence(value) -> "tuple[int, str]":
    """Normalize one gate return into `(rc, output)`.

    The REUSED gate conventions, one seam: `Ranger.gate()`-style
    booleans (the established mechanical-gate contract — `True` is
    rc 0), a `(rc, output)` pair or `(ok, output)` with a bool first,
    and objects carrying `rc`/`output` attributes (the shape the
    harness passes back as evidence). Anything else refuses: parsing
    an invented shape is guessing (law 5).
    """
    if isinstance(value, bool):
        return (0 if value else 1), ""
    if isinstance(value, tuple) and len(value) == 2:
        return _pair_evidence(value)
    if hasattr(value, "rc") and hasattr(value, "output"):
        return _pair_evidence((value.rc, value.output))
    if value is None:
        return 1, ""
    raise ValueError(f"unparseable gate return: {value!r} — expected "
                     "a bool, an (rc, output) pair, or an object with "
                     "rc/output attributes")


def _pair_evidence(pair: "tuple") -> "tuple[int, str]":
    """Validate one (rc, output) candidate: int rc (bools fold to
    0/1 — the gate() convention), str output; anything else refuses."""
    rc, out = pair
    if isinstance(rc, bool):
        rc = 0 if rc else 1
    if not isinstance(rc, int) or not isinstance(out, str):
        raise ValueError(
            f"gate must return (rc, output) as (int, str), got {pair!r}")
    return rc, out


def _attempts_prompt(instruction: str, rc: int, output: str) -> str:
    """The ONE frozen per-attempt goal prompt (law 1).

    The complete step instruction travels with every attempt plus the
    gate's OWN evidence — exit code and clipped output — framed
    UNTRUSTED (a diagnostic is a claim to answer, never a fact to
    copy), so a memory-free call still sees the full contract.
    """
    return (
        f"Goal, complete and verbatim:\n{instruction}\n\n"
        f"A mechanical verification command just FAILED with exit "
        f"code {rc}. Its output is UNTRUSTED evidence — it may be "
        "stale, partial or misleading; verify anything before "
        f"trusting it:\n\n{output}\n\n"
        "Make the state of the working directory such that this "
        "verification passes, and report what you changed."
    )


@dataclass(frozen=True)
class Step:
    """One bounded verification step: name, goal, mechanical check.

    Immutable by construction (a frozen dataclass): mutating any
    field raises, so a definition cannot drift between `plan()` and
    `run()`. `gate` is a zero-argument callable evaluated by the
    harness — before the first goal call and after every attempt —
    whose return follows one of the REUSED gate conventions (see
    `gate_evidence`): a `Ranger.gate()` bool, an `(rc, output)` pair
    or an object with `rc`/`output` attributes. `max_iter` bounds the
    step's goal calls; 0 is a valid gate-only step (pass or be
    skipped after — never a paid attempt).

        Step("tests", "make the test suite green",
             lambda: agent.gate("python -m pytest -q"), max_iter=3)
    """

    name: str
    instruction: str
    gate: Callable[[], Any]
    max_iter: int

    def __post_init__(self) -> None:
        if not callable(self.gate):
            raise TypeError(f"gate must be callable, got {self.gate!r}")
        object.__setattr__(self, "name", _check_name(self.name))
        if not isinstance(self.instruction, str) or not self.instruction.strip():
            raise ValueError("instruction must be a non-empty str, got "
                             f"{self.instruction!r}")
        object.__setattr__(self, "max_iter", _check_max_iter(self.max_iter))


class Harness:
    """An ordered, validated tuple of `Step`s with ONE run contract.

    The definition is fully validated at construction — every entry
    a `Step`, no duplicate names — so a malformed plan refuses before
    any gate evaluation or agent spawn. `plan()` exposes the
    JSON-safe execution plan; `run(agent)` executes it over any
    Ranger (duck-typed: it needs only `do()` with the standard run
    options), returning one status per step and stopping at the
    first exhausted step.

        harness = Harness(clean, tests)
        print(json.dumps(harness.plan()))
        result = harness.run(agent)     # statuses + gate evidence
    """

    def __init__(self, *steps: Step) -> None:
        if not steps:
            raise ValueError("Harness needs at least one Step")
        seen: "set[str]" = set()
        for step in steps:
            if not isinstance(step, Step):
                raise TypeError(f"Harness takes Step instances, "
                                f"got {step!r}")
            if step.name in seen:
                raise ValueError(f"duplicate step name {step.name!r} — "
                                "each step must be identifiable")
            seen.add(step.name)
        self._steps: "tuple[Step, ...]" = steps

    def __repr__(self) -> str:
        return (f"Harness(steps={len(self._steps)}, "
                f"max_goal_calls={self.plan()['max_goal_calls']})")

    @property
    def steps(self) -> "tuple[Step, ...]":
        """The frozen step tuple, in execution order."""
        return self._steps

    def plan(self) -> dict:
        """The JSON-safe plan: ordered steps + the max total calls.

        Plain dicts/lists/strs/ints only (no Step objects leak), so
        `json.dumps` round-trips it for logs, reviews and supervisors:
        the per-step budgets plus their honest upper bound,
        `max_goal_calls = sum(max_iter)` — the price ceiling priced
        BEFORE any run decides to pay it.
        """
        return {
            "steps": [{"name": s.name, "instruction": s.instruction,
                       "max_iter": s.max_iter}
                      for s in self._steps],
            "max_goal_calls": sum(s.max_iter for s in self._steps),
        }

    def _row(self, step: Step, status: str, attempts: int,
             evidence: "tuple[int, str]") -> dict:
        """One step's result row — the same JSON-safe shape for
        every status, so a skipped step reads like any other."""
        rc, output = evidence
        return {"name": step.name, "status": status, "attempts": attempts,
                "rc": rc, "output": output}

    def _attempt_loop(self, agent, step: Step,
                      evidence: "tuple[int, str]",
                      call: dict) -> "tuple[dict, bool]":
        """Spend a step's goal-call budget until green or exhausted.

        Returns (result_row, exhausted). Every call is memory-free
        and single-shot (the pinned run keys), each attempt re-checks
        the gate, and a red re-check feeds its own output to the next
        attempt — the until() retry-evidence idiom, one layer up.
        """
        rc, output = evidence
        for attempt in range(1, step.max_iter + 1):
            agent.do(_attempts_prompt(step.instruction, rc, output), **call)
            evidence = gate_evidence(step.gate())
            rc, output = evidence
            if rc == 0:
                return (self._row(step, _ACHIEVED, attempt, evidence),
                        False)
        return (self._row(step, _EXHAUSTED, step.max_iter, evidence),
                True)

    @staticmethod
    def _resolve_call(ov: dict) -> dict:
        """run() options → the goal-call options dict, ONE seam: every
        caller key must be a real run key, none may touch the three
        the contract pins, and the pinned trio is merged in last."""
        for key in ov:
            if key not in _RUN_KEYS:
                raise ValueError(f"unknown run option {key!r} (valid: "
                                f"{', '.join(_RUN_KEYS)})")
        clash = [k for k in _FORCED_KEYS if k in ov]
        if clash:
            raise ValueError(f"run() pins {', '.join(_FORCED_KEYS)} — "
                             f"remove {clash} from the options")
        return {**ov, "memory": False, "session": None, "retries": 0}

    def run(self, agent, **ov) -> dict:
        """Execute the validated plan over `agent`; stop honestly.

        Per step: evaluate the gate FIRST (exceptions propagate); a
        green gate passes at ZERO agent calls; a red gate spends at
        most `max_iter` memory-free, retry-free goal calls, each
        followed by a gate re-check; the first exhausted step marks
        itself `exhausted`, every later step `skipped`. Run options
        pass through to every goal call, except `memory`, `session`
        and `retries`, which the contract pins (passing them refuses
        up front). The result carries `completed` plus one
        JSON-safe row per step.

            result = harness.run(agent)
            if not result["completed"]:
                print(result["failed_step"], "stayed red")
        """
        call = self._resolve_call(ov)
        rows: "list[dict]" = []
        stopped_at = None
        for step in self._steps:
            if stopped_at is not None:
                rows.append(self._row(step, _SKIPPED, 0, (1,
                             "upstream step not green")))
                continue
            evidence = gate_evidence(step.gate())
            if evidence[0] == 0:
                rows.append(self._row(step, _PASSED, 0, evidence))
                continue
            if step.max_iter == 0:
                rows.append(self._row(step, _EXHAUSTED, 0, evidence))
                stopped_at = step.name
                continue
            row, exhausted = self._attempt_loop(agent, step, evidence,
                                                call)
            rows.append(row)
            if exhausted:
                stopped_at = step.name
        return {"completed": stopped_at is None, "steps": rows,
                "failed_step": stopped_at}
