"""Issue #93: recording harness decisions + offline replay.

`Harness.run(agent, trace=[...])` records ONE ordered stream of
JSON-safe events — the plan header, every gate evaluation (step,
attempt, gate identity, observed rc/output), every rendered goal
prompt, and the final result; `Harness.replay(events)` walks the SAME
control flow with NO shell and NO model, binding each event to the
definition and refusing the FIRST divergence with a ValueError that
names its index. All offline, like the rest of the suite.
"""

import json
from unittest import mock

import pytest

from ranger import Harness, Step

#: both spawn seams — replay must touch neither, ever
GATE_SPAWN = "ranger.subprocess.Popen"
SYNC_SPAWN = "ranger._engine._Popen"


class RecordingAgent:
    """Duck-typed Ranger: records every do() prompt + run options."""

    def __init__(self):
        self.calls = []            # (prompt, ov) per goal call

    def do(self, prompt, **ov):
        self.calls.append((prompt, ov))
        return "fixed it"


class ScriptedGate:
    """A step gate replaying (rc, output) pairs in order, counting
    evaluations so a test can prove replay never ran it."""

    def __init__(self, *returns):
        self.returns = list(returns)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.returns.pop(0)


def record(*steps):
    """Run one harness over the recording agent, capture the trace."""
    agent = RecordingAgent()
    trace = []
    result = Harness(*steps).run(agent, trace=trace)
    return result, trace, agent


def through_json(trace):
    """The REAL round trip: serialize and parse back like a file."""
    return json.loads(json.dumps(trace))


# ------------------------------------------------------------------ #
# the event stream: JSON-safe, ordered, one event per decision

def test_trace_opens_with_a_whole_definition_header():
    gate = ScriptedGate((2, "2 tests failed"), True)
    step = Step("tests", "make tests green", gate, max_iter=2)
    _, trace, _ = record(step)
    header = trace[0]
    assert header["kind"] == "plan"
    assert header["steps"] == [{
        "name": "tests", "instruction": "make tests green",
        "max_iter": 2, "gate": header["steps"][0]["gate"]}]
    assert isinstance(header["steps"][0]["gate"], str) \
        and header["steps"][0]["gate"]
    assert header["max_goal_calls"] == 2


def test_trace_records_each_gate_and_goal_event_in_order():
    gate = ScriptedGate((2, "2 tests failed"), True)
    step = Step("tests", "make tests green", gate, max_iter=2)
    _, trace, _ = record(step)
    kinds = [e["kind"] for e in trace]
    assert kinds == ["plan", "gate", "goal", "gate", "result"]
    header = trace[0]["steps"][0]
    assert trace[1] == {"kind": "gate", "step": "tests", "attempt": 0,
                        "gate": header["gate"], "rc": 2,
                        "output": "2 tests failed"}
    assert trace[2]["attempt"] == 1               # the first attempt
    assert "make tests green" in trace[2]["prompt"]
    assert trace[3]["attempt"] == 1               # re-check after it
    assert trace[3]["rc"] == 0                    # turned green


def test_trace_is_json_safe_and_closes_with_the_result():
    gate = ScriptedGate((2, "2 tests failed"), True)
    step = Step("tests", "make tests green", gate, max_iter=2)
    _, trace, _ = record(step)
    assert through_json(trace) == trace            # JSON round-trips
    assert trace[-1]["kind"] == "result"
    assert trace[-1]["completed"] is True
    types = {type(v).__name__ for e in trace for v in e.values()}
    types |= {type(v).__name__ for row in trace[-1]["steps"]
              for v in row.values()}
    assert types <= {"str", "int", "bool", "list", "dict",
                     "NoneType"}


def test_run_refuses_a_non_list_trace():
    step = Step("tests", "goal", lambda: True, max_iter=1)
    with pytest.raises(ValueError, match="trace must be a list"):
        Harness(step).run(RecordingAgent(), trace="not-a-list")


# ------------------------------------------------------------------ #
# round trips: JSON in, same outcome out — pass, achieve, exhaust

def test_replay_reproduces_a_green_run_exactly():
    step = Step("green", "already satisfied", lambda: True, max_iter=2)
    result, trace, _ = record(step)
    assert result["completed"] is True
    assert Harness(step).replay(through_json(trace)) == result


def test_replay_reproduces_an_achieved_run_with_attempts():
    gate = ScriptedGate((1, "first failure"), (1, "second failure"),
                       True)
    step = Step("tests", "make tests green", gate, max_iter=3)
    result, trace, _ = record(step)
    assert result["steps"][0]["status"] == "achieved"
    assert result["steps"][0]["attempts"] == 2
    assert Harness(step).replay(through_json(trace)) == result


def test_exhausted_run_round_trips_and_skips_downstream():
    tests_gate = ScriptedGate((1, "still red"), (1, "still red"),
                              (1, "still red"))
    ship_gate = ScriptedGate(True)
    tests = Step("tests", "make tests green", tests_gate, max_iter=2)
    ship = Step("ship", "tag the release", ship_gate, max_iter=1)
    result, trace, agent = record(tests, ship)
    assert result["completed"] is False
    assert result["failed_step"] == "tests"
    assert [s["status"] for s in result["steps"]] == \
        ["exhausted", "skipped"]
    assert len(agent.calls) == 2
    replayed = Harness(tests, ship).replay(through_json(trace))
    assert replayed == result
    assert ship_gate.calls == 0       # skipped: no gate, live or replay
    assert Harness(tests, ship).replay(trace)["completed"] is False


def test_replay_spawns_no_shell_and_pays_no_model_calls():
    """The offline twin: neither spawn seam may fire during replay —
    the trace alone decides every branch."""
    gate = ScriptedGate((1, "missing"), (1, "still missing"))
    step = Step("tests", "make tests green", gate, max_iter=1)
    harness = Harness(step)
    _, trace, _ = record(step)
    with mock.patch(GATE_SPAWN) as gate_spawn, \
            mock.patch(SYNC_SPAWN) as engine_spawn:
        replayed = harness.replay(through_json(trace))
    gate_spawn.assert_not_called()
    engine_spawn.assert_not_called()
    assert replayed["steps"][0]["status"] == "exhausted"


def test_replay_needs_no_agent_at_all():
    """replay(events) takes no agent: structurally zero model calls."""
    step = Step("check", "verify the state", lambda: True, max_iter=1)
    harness = Harness(step)
    _, trace, _ = record(step)
    assert harness.replay(list(trace))["completed"] is True


# ------------------------------------------------------------------ #
# tampering: every divergence refuses, naming its index

def red_two_step():
    """A completed run of: red→achieved (2 gate events, 1 goal),
    then a green pre-gate — the tampering fixture."""
    tests = Step("tests", "make tests green",
                 ScriptedGate((1, "missing"), True), max_iter=2)
    ship = Step("ship", "tag the release", ScriptedGate(True),
                max_iter=1)
    result, trace, _ = record(tests, ship)
    return (tests, ship), result, trace


def test_missing_event_refuses():
    steps, _, trace = red_two_step()
    dropped = [e for e in trace if not (e["kind"] == "goal" and
                                         e["attempt"] == 1)]
    with pytest.raises(ValueError,
                       match=r"not a 'goal' event"):
        Harness(*steps).replay(dropped)


def test_extra_event_refuses():
    steps, _, trace = red_two_step()
    padded = list(trace)
    padded.append(dict(padded[1]))          # duplicate one gate at END
    with pytest.raises(ValueError, match="extra event"):
        Harness(*steps).replay(padded)


def test_reordered_events_refuse():
    steps, _, trace = red_two_step()
    shuffled = list(trace)
    shuffled[1], shuffled[2] = shuffled[2], shuffled[1]
    with pytest.raises(ValueError,
                       match=r"not a 'gate' event"):
        Harness(*steps).replay(shuffled)


def test_swapped_step_events_refuse():
    """Two well-formed gate events of DIFFERENT steps, swapped: the
    step binding catches what a shape check alone never would."""
    steps, _, trace = red_two_step()
    swapped = list(trace)
    first_gate = 1
    ship_gate = [i for i, e in enumerate(swapped)
                 if e["kind"] == "gate" and e["step"] == "ship"][0]
    swapped[first_gate], swapped[ship_gate] = \
        swapped[ship_gate], swapped[first_gate]
    with pytest.raises(ValueError, match="names step 'ship'"):
        Harness(*steps).replay(swapped)


def test_changed_instruction_invalidates_replay():
    """The issue's acceptance: a changed executed prompt refuses."""
    steps, _, trace = red_two_step()
    edited = [dict(e) for e in trace]
    edited[2]["prompt"] = edited[2]["prompt"].replace("green", "GREE")
    with pytest.raises(ValueError, match="prompt for step 'tests'"):
        Harness(*steps).replay(edited)


def test_changed_definition_instruction_invalidates_replay():
    """Ditto from the OTHER side: same trace, drifted definition."""
    tests = Step("tests", "make tests GREEEN",
                 ScriptedGate((1, "missing"), True), max_iter=2)
    ship = Step("ship", "tag the release", ScriptedGate(True),
                max_iter=1)
    _, trace = red_two_step()[1], red_two_step()[2]
    with pytest.raises(ValueError, match="instruction of step 0"):
        Harness(tests, ship).replay(list(trace))


def test_changed_gate_result_invalidates_replay():
    """The issue's acceptance: a tampered rc in the record diverges —
    the next rendered prompt names the first divergent event."""
    steps, _, trace = red_two_step()
    forged = [dict(e) for e in trace]
    forged[1]["rc"] = 3                        # the red pre-gate
    with pytest.raises(ValueError,
                       match=r"event 2: the rendered goal prompt for "
                             r"step 'tests' attempt 1"):
        Harness(*steps).replay(forged)


def test_changed_outcome_event_refuses():
    """Flipping the recorded result alone is still caught: the
    recomputed outcome no longer matches the record."""
    steps, result, trace = red_two_step()
    forged = list(trace)
    with pytest.raises(ValueError, match="outcome diverges"):
        steps and Harness(*steps).replay(
            forged[:-1] + [{"kind": "result",
                            "completed": not result["completed"],
                            "steps": result["steps"],
                            "failed_step": result["failed_step"]}])


def test_changed_gate_identity_in_the_trace_refuses():
    """Forging the recorded gate identity of an event refuses: the
    event no longer names the gate the definition carries."""
    steps, _, trace = red_two_step()
    forged = [dict(e) for e in trace]
    forged[1]["gate"] = "forged#identity"
    with pytest.raises(ValueError,
                       match=r"gate of step 'tests' changed"):
        Harness(*steps).replay(forged)


def test_changed_definition_gate_command_invalidates_replay():
    """The issue's acceptance from the definition side: the same
    trace replayed against a harness whose gate COMMAND changed —
    the identity digests the gate source, the plan header refuses
    before any event replays."""
    steps, _, trace = red_two_step()
    drift = (Step("tests", "make tests green",
                  lambda: (1, "missing"), max_iter=2),
             Step("ship", "tag the release", ScriptedGate(True),
                  max_iter=1))
    with pytest.raises(ValueError, match="gate of step 0 .*changed"):
        Harness(*drift).replay(list(trace))


def test_malformed_events_refuse():
    steps, _, trace = red_two_step()
    bad_shapes = [
        "not a dict",
        {**trace[1], "extra": 1},
        {k: v for k, v in trace[1].items() if k != "rc"},
        {**trace[1], "rc": "zero"},
        {**trace[1], "attempt": True},
        {**trace[2], "prompt": 7},
    ]
    for bad in bad_shapes:
        with pytest.raises(ValueError, match=r"event [12]"):
            Harness(*steps).replay([trace[0], bad] + trace[2:])


def test_aborted_run_trace_honestly_refuses_replay():
    """A gate that RAISES aborts the run: the trace carries events
    but no result event — replay refuses instead of guessing one."""
    def exploding_gate():
        raise RuntimeError("gate tooling broke")

    step = Step("tests", "goal", exploding_gate, max_iter=1)
    harness = Harness(step)
    trace = []
    with pytest.raises(RuntimeError, match="gate tooling broke"):
        harness.run(RecordingAgent(), trace=trace)
    assert [e["kind"] for e in trace] == ["plan"]    # nothing ran
    with pytest.raises(ValueError, match="ended early"):
        harness.replay(trace)


def test_replay_refuses_non_list_events():
    step = Step("tests", "goal", lambda: True, max_iter=1)
    with pytest.raises(ValueError, match="events must be a list"):
        Harness(step).replay({"kind": "plan"})


# ------------------------------------------------------------------ #
# the REAL file round trip: JSON on disk in, same outcome out

def test_replay_works_from_a_real_json_file(tmp_path):
    gate = ScriptedGate((1, "missing file"), True)
    steps = (Step("state", "create the file the check wants", gate,
                  max_iter=1),)
    harness = Harness(*steps)
    result, trace, _ = record(*steps)
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(trace))          # a REAL file on disk

    from_disk = Harness(*steps).replay(json.loads(path.read_text()))
    assert from_disk == result
    assert [s["status"] for s in from_disk["steps"]] == ["achieved"]

    tampered = json.loads(path.read_text())     # edit the instruction
    tampered[0]["steps"][0]["instruction"] = "create something else"
    tamper_path = tmp_path / "tampered.json"
    tamper_path.write_text(json.dumps(tampered))
    with pytest.raises(ValueError, match="instruction of step 0"):
        Harness(*steps).replay(json.loads(tamper_path.read_text()))


def test_replayed_gate_is_never_evaluated_again():
    """Replay answers gate decisions from the RECORD: mutating the
    gate object afterwards must change nothing about the outcome."""
    gate = ScriptedGate((1, "missing"), True)
    step = Step("tests", "make tests green", gate, max_iter=2)
    harness = Harness(step)
    _, trace, _ = record(step)
    gate.returns = [1, 1, 1]                    # would now stay red
    replayed = harness.replay(through_json(trace))
    assert replayed["steps"][0]["status"] == "achieved"
