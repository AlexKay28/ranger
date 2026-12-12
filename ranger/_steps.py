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

Decisions are RECORDABLE as ONE ordered stream of JSON-safe events
(issue #93): `run(agent, trace=list)` appends them, `Harness.replay`
walks the SAME control flow offline — no shell, no model — refusing
malformed, missing, extra or divergent events with a `ValueError`
that names the first bad index.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from inspect import getsource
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


# ------------------------------------------------------------------ #
# issue #93: the ONE ordered event stream — `run` records it,
# `Harness.replay` walks it offline with the SAME control flow

#: the exact key set each event kind carries — anything else (a
#: missing key, an unknown extra one) is malformed and refuses
_GATE_EVENT_KEYS = frozenset(("kind", "step", "attempt", "gate", "rc",
                              "output"))
_GOAL_EVENT_KEYS = frozenset(("kind", "step", "attempt", "prompt"))
_PLAN_EVENT_KEYS = frozenset(("kind", "steps", "max_goal_calls"))
_RESULT_EVENT_KEYS = frozenset(("kind", "completed", "steps",
                                "failed_step"))


def _plain_int(value) -> bool:
    """True for a REAL int (bools refused — `True` is not an rc)."""
    return isinstance(value, int) and not isinstance(value, bool)


def _gate_identity(gate) -> str:
    """A STABLE, process-independent identity for one gate callable.

    A gate is arbitrary code, so "its exact definition" means the most
    precise thing that survives JSON and a fresh process: the callable's
    module + qualified name, plus a digest of its SOURCE when
    inspectable — so editing the command inside a `lambda: agent.gate(
    "pytest -q")` changes the identity and invalidates every trace that
    recorded it. When source is unavailable (builtins, C-callables,
    REPL definitions) the identity falls back to a memory-address-free
    repr: it still names the callable, but two black-box callables with
    the same repr share an identity — the per-event rc/output checks
    remain the tamper barrier there, and the limit is documented.
    """
    try:
        source = getsource(gate)
    except (OSError, TypeError):
        source = ""
    name = getattr(gate, "__qualname__", "") or type(gate).__qualname__
    module = getattr(gate, "__module__", "") or type(gate).__module__
    if source:
        digest = hashlib.sha256(source.encode("utf-8")).hexdigest()[:12]
        return f"{module}.{name}#{digest}"
    scrubbed = re.sub(r"0x[0-9a-fA-F]+", "0xX", repr(gate))
    return f"{module}.{name}:{scrubbed}"


def _check_event(event, keys, index, kind: str) -> dict:
    """Validate one popped event's SHAPE before anything else: right
    kind, a dict with exactly the expected keys, a real `kind` string
    — a malformed event (or the wrong event sitting in the stream, as
    with missing/reordered traces) refuses at its own index, never a
    guessed read."""
    if not isinstance(event, dict):
        raise ValueError(f"event {index} is malformed or out of "
                         f"place: expected a {kind} event (a JSON "
                         f"dict), got {type(event).__name__}")
    if event.get("kind") != kind:
        raise ValueError(f"event {index} is {event.get('kind')!r}, "
                         f"not a {kind!r} event — the events are "
                         "missing, extra or reordered")
    if set(event) != keys:
        raise ValueError(f"event {index} is malformed or out of "
                         f"place: expected a {kind} event with keys "
                         f"{sorted(keys)}, got "
                         f"{sorted(map(str, event))}")
    for key in ("step", "gate", "output", "prompt"):
        if key in keys and not isinstance(event.get(key), str):
            raise ValueError(f"event {index} is malformed: {key} must "
                             "be a str")
    return event


class _LiveSeam:
    """The REAL execution seam: evaluate the gate, pay the goal call —
    and, when a recorder is attached, append each event as it happens."""

    def __init__(self, agent, call: dict, recorder) -> None:
        self._agent = agent
        self._call = call
        self._rec = recorder

    def gate(self, step: Step, attempt: int) -> "tuple[int, str]":
        """Evaluate one gate (or gate re-check) and record it."""
        evidence = gate_evidence(step.gate())
        if self._rec is not None:
            self._rec.gate(step, attempt, evidence)
        return evidence

    def goal(self, step: Step, attempt: int, prompt: str) -> None:
        """Pay ONE memory-free goal call and record the exact prompt."""
        if self._rec is not None:
            self._rec.goal(step, attempt, prompt)
        self._agent.do(prompt, **self._call)


class _Recorder:
    """The append-side sink: turns live decisions into JSON-safe
    events on the caller's list — exact key sets per kind, matching
    `_check_event` on the replay side."""

    def __init__(self, out: list) -> None:
        self._out = out

    def gate(self, step: Step, attempt: int,
             evidence: "tuple[int, str]") -> None:
        """One gate evaluation: the step, the attempt number, the
        gate's identity and the OBSERVED rc/output it returned."""
        rc, output = evidence
        self._out.append({"kind": "gate", "step": step.name,
                          "attempt": attempt,
                          "gate": _gate_identity(step.gate),
                          "rc": rc, "output": output})

    def goal(self, step: Step, attempt: int, prompt: str) -> None:
        """One goal call: the exact RENDERED prompt that crossed the
        seam (instruction + UNTRUSTED gate evidence, verbatim)."""
        self._out.append({"kind": "goal", "step": step.name,
                          "attempt": attempt, "prompt": prompt})


class _ReplaySeam:
    """The OFFLINE twin of `_LiveSeam` — NO shell, NO model.

    Every control-flow decision the live seam answers by evaluating
    the world, the replay seam answers by popping the next recorded
    event and BINDING it to the definition: right kind, right step,
    right attempt number, right gate identity, right prompt — the
    first divergence names its index and refuses with ValueError.
    """

    def __init__(self, harness, events: list) -> None:
        self._harness = harness
        self._events = events
        self._i = 0

    def _take(self, expected: str):
        """Pop the next event or refuse: a trace that ends before the
        control flow does is MISSING events, never padded out."""
        if self._i >= len(self._events):
            raise ValueError(f"trace ended early: expected {expected} "
                             f"at index {self._i}")
        event = self._events[self._i]
        self._i += 1
        return event, self._i - 1

    def _bind_step(self, event, index, name: str,
                   attempt: int) -> None:
        """Check one event's step binding after `_check_event`: the
        right step name and the right attempt number."""
        if event["step"] != name:
            raise ValueError(f"event {index} names step "
                            f"{event['step']!r} but the run is "
                            f"executing {name!r}")
        if not _plain_int(event["attempt"]) or \
                event["attempt"] != attempt:
            raise ValueError(f"event {index} carries attempt "
                             f"{event['attempt']!r}, expected {attempt}")

    def header(self) -> None:
        """Bind the trace's plan header to the WHOLE live definition:
        changing any instruction, budget, name or gate command since
        recording refuses before a single event is replayed."""
        event, index = self._take("a plan header at index 0")
        _check_event(event, _PLAN_EVENT_KEYS, index, "plan")
        head = self._harness._plan_event()
        for pos, (seen, want) in enumerate(zip(event["steps"],
                                              head["steps"])):
            for key in ("name", "instruction", "max_iter", "gate"):
                if seen.get(key) != want[key]:
                    raise ValueError(
                        f"event {index}: the {key} of step {pos} "
                        f"({want['name']!r}) changed since recording — "
                        "the definition diverges from the trace")
        if (event["max_goal_calls"] != head["max_goal_calls"]
                or len(event["steps"]) != len(head["steps"])):
            raise ValueError(f"event {index}: the step list or its "
                             "max_goal_calls changed since recording")

    def gate(self, step: Step, attempt: int) -> "tuple[int, str]":
        """Answer one gate evaluation from the RECORD, refusing any
        identity or shape divergence — the gate itself never runs."""
        event, index = self._take(f"a gate event for step {step.name!r} "
                                  f"attempt {attempt}")
        _check_event(event, _GATE_EVENT_KEYS, index, "gate")
        self._bind_step(event, index, step.name, attempt)
        if event["gate"] != _gate_identity(step.gate):
            raise ValueError(f"event {index}: the gate of step "
                             f"{step.name!r} changed since recording — "
                             "a different command is not this trace's "
                             "command")
        if not _plain_int(event["rc"]) or not isinstance(event["output"],
                                                         str):
            raise ValueError(f"event {index} is malformed: gate rc/output "
                             f"must be (int, str), got "
                             f"({event['rc']!r}, {event['output']!r})")
        return event["rc"], event["output"]

    def goal(self, step: Step, attempt: int, prompt: str) -> None:
        """Bind the RE-RENDERED attempt prompt to the recorded one —
        the seam that makes a changed instruction or a changed gate
        result invalidate replay (both would render a different
        prompt). No agent call: the goal never runs."""
        event, index = self._take(f"a goal event for step {step.name!r} "
                                  f"attempt {attempt}")
        _check_event(event, _GOAL_EVENT_KEYS, index, "goal")
        self._bind_step(event, index, step.name, attempt)
        if event["prompt"] != prompt:
            raise ValueError(f"event {index}: the rendered goal prompt "
                             f"for step {step.name!r} attempt {attempt} "
                             "diverges from the trace — the instruction "
                             "or the recorded gate evidence changed")

    def result(self, wanted: dict) -> None:
        """Bind the recomputed FINAL outcome to the recorded one, then
        refuse ANY leftover event: a trace matching the run exactly,
        nothing extra."""
        event, index = self._take("a result event")
        _check_event(event, _RESULT_EVENT_KEYS, index, "result")
        recorded = {"kind": "result", "completed": wanted["completed"],
                    "steps": wanted["steps"],
                    "failed_step": wanted["failed_step"]}
        if event != recorded:
            raise ValueError(f"event {index}: the replayed outcome "
                             "diverges from the recorded result — a "
                             "recorded status, rc, output or count "
                             "was changed")
        if self._i < len(self._events):
            raise ValueError(f"the run ended at index {self._i} but the "
                             f"trace carries {len(self._events) - self._i}"
                             " extra event(s) beyond it")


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

    def _plan_event(self) -> dict:
        """The trace's plan HEADER: `plan()` plus a stable identity per
        gate — the whole definition, bound before any event replays."""
        plan = self.plan()
        for entry, step in zip(plan["steps"], self._steps):
            entry["gate"] = _gate_identity(step.gate)
        return {"kind": "plan", "steps": plan["steps"],
                "max_goal_calls": plan["max_goal_calls"]}

    def _row(self, step: Step, status: str, attempts: int,
             evidence: "tuple[int, str]") -> dict:
        """One step's result row — the same JSON-safe shape for
        every status, so a skipped step reads like any other."""
        rc, output = evidence
        return {"name": step.name, "status": status, "attempts": attempts,
                "rc": rc, "output": output}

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

    def _drive(self, seam) -> dict:
        """The ONE control flow both consumers walk (issue #93): the
        live seam evaluates the world, the replay seam reads the
        record — identical decisions either way.

        Per step: the gate first; green passes at ZERO goal calls;
        red spends at most `max_iter` attempts, each re-checked; the
        first exhausted step stops the harness and every downstream
        step reports `skipped`.
        """
        rows: "list[dict]" = []
        stopped_at = None
        for step in self._steps:
            if stopped_at is not None:
                rows.append(self._row(step, _SKIPPED, 0, (1,
                             "upstream step not green")))
                continue
            evidence = seam.gate(step, 0)
            rc, output = evidence
            if rc == 0:
                rows.append(self._row(step, _PASSED, 0, evidence))
                continue
            if step.max_iter == 0:
                rows.append(self._row(step, _EXHAUSTED, 0, evidence))
                stopped_at = step.name
                continue
            row, exhausted = self._attempts(seam, step, evidence)
            rows.append(row)
            if exhausted:
                stopped_at = step.name
        return {"completed": stopped_at is None, "steps": rows,
                "failed_step": stopped_at}

    def _attempts(self, seam, step: Step,
                   evidence: "tuple[int, str]") -> "tuple[dict, bool]":
        """Spend a step's goal-call budget until green or exhausted.

        Returns (result_row, exhausted). Every attempt renders ONE
        frozen prompt from the latest gate evidence, the seam pays or
        validates it, and the gate is re-checked after every attempt —
        a red re-check feeds its own output to the next attempt (the
        until() retry-evidence idiom, one layer up).
        """
        rc, output = evidence
        for attempt in range(1, step.max_iter + 1):
            seam.goal(step, attempt,
                      _attempts_prompt(step.instruction, rc, output))
            evidence = seam.gate(step, attempt)
            rc, output = evidence
            if rc == 0:
                return (self._row(step, _ACHIEVED, attempt, evidence),
                        False)
        return (self._row(step, _EXHAUSTED, step.max_iter, evidence),
                True)

    def run(self, agent, trace=None, **ov) -> dict:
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

        `trace` (a list, issue #93) records the run's decisions as
        ONE ordered JSON-safe event stream — the plan header, every
        gate evaluation with its identity + observed rc/output, every
        rendered goal prompt, and the final result — ready for
        `json.dumps` and offline `replay`. An ABORTED run (a raised
        exception) leaves the trace header-and-events WITHOUT a
        result event, and such a trace honestly refuses to replay.

            result = harness.run(agent)
            if not result["completed"]:
                print(result["failed_step"], "stayed red")
        """
        call = self._resolve_call(ov)
        if trace is not None and not isinstance(trace, list):
            raise ValueError(f"trace must be a list to append events "
                             f"to, got {type(trace).__name__}")
        events = trace
        recorder = None
        if events is not None:
            events.append(self._plan_event())
            recorder = _Recorder(events)
        result = self._drive(_LiveSeam(agent, call, recorder))
        if recorder is not None:
            events.append({"kind": "result", "completed":
                           result["completed"], "steps": result["steps"],
                           "failed_step": result["failed_step"]})
        return result

    def replay(self, events) -> dict:
        """Replay a recorded trace OFFLINE (issue #93) and return the
        same `run()`-shaped result.

        NO shell command, NO model call, NO gate evaluation: the SAME
        control flow walks the RECORDED events, binding each one to
        the definition as it goes (right kind, step, attempt, gate
        identity, prompt) and refusing the FIRST divergence with a
        `ValueError` naming its index — malformed, missing, extra,
        reordered, or a definition that changed since recording
        (instruction, budget, gate command, outcome). A reproduction
        proves the definition still matches the trace; it is NOT a
        fresh verification of the live world (issue #93 docs).
        """
        if not isinstance(events, list):
            raise ValueError(f"events must be a list of recorded "
                             f"events, got {type(events).__name__}")
        seam = _ReplaySeam(self, events)
        seam.header()
        return self._drive_and_check(seam)

    def _drive_and_check(self, seam) -> dict:
        """Drive the shared control flow, then bind the final result
        event (and refuse leftovers) — replay only."""
        result = self._drive(seam)
        seam.result(result)
        return result
