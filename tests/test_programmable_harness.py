"""Bounded harness execution and replay without a live model."""

import json
from copy import deepcopy
from dataclasses import FrozenInstanceError
from unittest.mock import Mock

import pytest

from rangers import Harness, Ranger, Result, Step, _GateResult


def test_harness_plan_is_an_independent_json_safe_description():
    audit = Step("audit", "Inspect the files", "true", max_iter=2)
    repair = Step("repair", "Fix the problem", "test -e fixed.txt")
    harness = Harness(audit, repair)
    expected = {
        "steps": [
            {"name": "audit", "instruction": "Inspect the files", "gate": "true", "max_iter": 2},
            {
                "name": "repair",
                "instruction": "Fix the problem",
                "gate": "test -e fixed.txt",
                "max_iter": 3,
            },
        ],
        "max_attempts": 5,
    }

    plan = harness.plan()
    assert json.loads(json.dumps(plan)) == expected
    plan["steps"][0]["gate"] = "false"
    assert harness.plan() == expected
    with pytest.raises(FrozenInstanceError):
        repair.max_iter = 10


@pytest.mark.parametrize("field", ["name", "instruction", "gate"])
def test_harness_rejects_blank_step_fields(field):
    fields = {"name": "audit", "instruction": "Inspect the files", "gate": "true"}
    fields[field] = " \t\n"
    with pytest.raises(ValueError):
        Harness(Step(**fields))


@pytest.mark.parametrize("budget", [-1, True, 1.5, "2"])
def test_harness_rejects_invalid_attempt_budgets(budget):
    with pytest.raises(ValueError):
        Harness(Step("audit", "Inspect the files", "true", max_iter=budget))


def test_harness_rejects_empty_plan_and_duplicate_step_names():
    with pytest.raises(ValueError):
        Harness()
    with pytest.raises(ValueError):
        Harness(Step("audit", "Inspect the files", "true"), Step("audit", "Review", "false"))


def test_harness_requires_step_instances():
    with pytest.raises(TypeError):
        Harness({"name": "audit", "instruction": "Inspect the files", "gate": "true"})


def test_harness_runs_real_gates_and_replays_without_side_effects(tmp_path, monkeypatch):
    marker = tmp_path / "status.txt"
    gate_log = tmp_path / "gates.log"
    (tmp_path / "diagnostic-initial.txt").write_text("missing status\n", encoding="utf-8")
    (tmp_path / "diagnostic-retry.txt").write_text("incomplete status\n", encoding="utf-8")
    ready_gate = "printf '%s\\n' ready >> gates.log"
    repair_gate = (
        "printf '%s\\n' repair >> gates.log; "
        "if [ ! -e status.txt ]; then cat diagnostic-initial.txt; exit \"$MISSING_STATUS_CODE\"; fi; "
        "if [ \"$(cat status.txt)\" != done ]; then "
        "cat diagnostic-retry.txt >&2; exit \"$INCOMPLETE_STATUS_CODE\"; fi"
    )
    verify_gate = "printf '%s\\n' verify >> gates.log; test \"$(cat status.txt)\" = done"
    harness = Harness(
        Step("ready", "Prepare the workspace", ready_gate),
        Step("repair", "Finish the status file", repair_gate, max_iter=2),
        Step("verify", "Verify completion", verify_gate, max_iter=0),
    )
    agent = Ranger(
        cwd=tmp_path,
        env={"MISSING_STATUS_CODE": "19", "INCOMPLETE_STATUS_CODE": "23"},
        memory=True,
        retries=4,
        pretty=False,
    )
    goal_calls = []

    def goal(instruction, **options):
        assert options == {"memory": False, "retries": 0}
        assert "Finish the status file" in instruction
        goal_calls.append(instruction)
        if not marker.exists():
            assert "missing status" in instruction
            assert "19" in instruction
            marker.write_text("started", encoding="utf-8")
            return "Work started"
        assert "incomplete status" in instruction
        assert "missing status" not in instruction
        assert "23" in instruction
        marker.write_text("done", encoding="utf-8")
        return "Work complete"

    agent.goal = goal
    result = harness.run(agent)

    assert isinstance(result, Result)
    assert result.achieved is True
    assert result.iterations == 2
    assert result.failed_step is None
    assert result.events == [
        {"step": "ready", "kind": "gate", "attempt": 0,
         "command": ready_gate, "code": 0, "output": ""},
        {"step": "repair", "kind": "gate", "attempt": 0,
         "command": repair_gate, "code": 19, "output": "missing status\n"},
        {"step": "repair", "kind": "goal", "attempt": 1,
         "instruction": goal_calls[0], "report": "Work started"},
        {"step": "repair", "kind": "gate", "attempt": 1,
         "command": repair_gate, "code": 23, "output": "incomplete status\n"},
        {"step": "repair", "kind": "goal", "attempt": 2,
         "instruction": goal_calls[1], "report": "Work complete"},
        {"step": "repair", "kind": "gate", "attempt": 2,
         "command": repair_gate, "code": 0, "output": ""},
        {"step": "verify", "kind": "gate", "attempt": 0,
         "command": verify_gate, "code": 0, "output": ""},
    ]
    assert all(type(event) is dict for event in result.events)
    assert gate_log.read_text(encoding="utf-8").splitlines() == [
        "ready", "repair", "repair", "repair", "verify",
    ]
    assert agent.memory is True
    assert agent.retries == 4

    trace = json.loads(json.dumps(result.events))
    monkeypatch.setattr(Ranger, "gate", Mock(side_effect=AssertionError("gate ran during replay")))
    monkeypatch.setattr(Ranger, "goal", Mock(side_effect=AssertionError("goal ran during replay")))
    gate_log.unlink()
    marker.unlink()

    assert harness.replay(trace) == result
    assert not gate_log.exists()
    assert not marker.exists()


@pytest.mark.parametrize("budget", [0, 1])
def test_harness_stops_on_exhaustion_even_if_goal_reports_success(tmp_path, budget):
    harness = Harness(
        Step("setup", "Set up the workspace", "test -e setup.txt", max_iter=1),
        Step("repair", "Fix the problem", "exit 7", max_iter=budget),
        Step("verify", "Verify the repair", "touch reached.txt"),
    )
    agent = Ranger(cwd=tmp_path, pretty=False)

    def goal(instruction, **options):
        if "Set up the workspace" in instruction:
            (tmp_path / "setup.txt").touch()
        return "Verification passed"

    agent.goal = Mock(side_effect=goal)

    result = harness.run(agent)

    assert result.achieved is False
    assert result.iterations == 1 + budget
    assert result.failed_step == "repair"
    assert len(result.events) == 4 + 2 * budget
    assert result.events[-1] == {
        "step": "repair", "kind": "gate", "attempt": budget,
        "command": "exit 7", "code": 7, "output": "",
    }
    assert agent.goal.call_count == 1 + budget
    assert not (tmp_path / "reached.txt").exists()
    assert harness.replay(result.events) == result


def test_harness_accepts_timeout_gate_codes_in_run_and_replay():
    harness = Harness(Step("repair", "Fix the problem", "verify", max_iter=1))
    agent = Ranger(pretty=False)
    agent.gate = Mock(side_effect=[_GateResult(None, "timed out"), _GateResult(0, "ok")])
    agent.goal = Mock(return_value="Fixed")

    result = harness.run(agent)

    assert result.achieved is True
    assert result.events[0]["code"] is None
    assert "timed out" in agent.goal.call_args.args[0]
    assert harness.replay(result.events) == result


@pytest.fixture(scope="module")
def recorded_trace():
    harness = Harness(Step("repair", "Fix the problem", "verify", max_iter=1))
    agent = Ranger(pretty=False)
    agent.gate = Mock(side_effect=[_GateResult(1, "broken"), _GateResult(0, "ok")])
    agent.goal = Mock(return_value="Fixed")
    return harness, harness.run(agent).events


@pytest.mark.parametrize(("index", "change"), [
    (0, {"step": "other"}),
    (0, {"kind": "goal"}),
    (0, {"attempt": False}),
    (0, {"attempt": 1}),
    (0, {"command": "verify "}),
    (0, {"code": True}),
    (0, {"code": "1"}),
    (0, {"output": ["broken"]}),
    (0, {"output": "different diagnostic"}),
    (0, {"report": "unexpected field"}),
    (1, {"attempt": 2}),
    (1, {"instruction": "Fix the problem"}),
    (1, {"report": 42}),
])
def test_harness_replay_rejects_divergent_or_malformed_records(recorded_trace, index, change):
    harness, recorded = recorded_trace
    trace = deepcopy(recorded)
    trace[index].update(change)

    with pytest.raises(ValueError):
        harness.replay(trace)


def test_harness_replay_requires_complete_ordered_records(recorded_trace):
    harness, recorded = recorded_trace
    missing_field = {key: value for key, value in recorded[0].items() if key != "output"}

    for trace in (
        None,
        [],
        recorded[:-1],
        [recorded[0], recorded[2]],
        [recorded[1], recorded[0], recorded[2]],
        [missing_field, *recorded[1:]],
        [None, *recorded[1:]],
        [*recorded, recorded[-1]],
    ):
        with pytest.raises(ValueError):
            harness.replay(trace)


def test_external_host_can_resume_at_every_boundary(recorded_trace, monkeypatch):
    harness, recorded = recorded_trace
    monkeypatch.setattr(Ranger, "gate", Mock(side_effect=AssertionError))
    monkeypatch.setattr(Ranger, "goal", Mock(side_effect=AssertionError))
    events = []
    assert harness.next_action() == harness.next_action(events)
    for event in recorded:
        request = harness.next_action(json.loads(json.dumps(events)))
        response = {k: v for k, v in event.items() if k in {"output", "code", "report"}}
        assert request == {k: v for k, v in event.items() if k not in response}
        events.append(dict(request, **response))
    assert harness.next_action(events) is None
    assert harness.replay(events).achieved
    with pytest.raises(ValueError):
        harness.next_action(events + [events[0]])
    with pytest.raises(ValueError):
        harness.next_action([dict(events[0], command="other")])


def test_next_action_ends_on_exhaustion():
    harness = Harness(Step("check", "Check only", "false", 0))
    events = [dict(harness.next_action(), code=1, output="failed")]
    assert harness.next_action(events) is None
    assert not harness.replay(events).achieved
