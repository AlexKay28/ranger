"""Global budgets, final checks, incremental execution, and trace envelopes."""

import json
from unittest.mock import Mock, call

import pytest

from rangers import Harness, Ranger, RangerTimeout, Step, _GateResult


def test_final_checks_catch_regressions_after_later_steps(tmp_path):
    harness = Harness(
        Step("prepare", "Prepare the package", "test -e package", 0),
        Step("publish", "Publish the package", "test -e published", 1),
        final_checks=("test -e package", "touch extra-verification"),
    )
    package = tmp_path / "package"
    package.touch()
    agent = Ranger(cwd=tmp_path, pretty=False)

    def publish(*args, **kwargs):
        package.unlink()
        (tmp_path / "published").touch()
        return "Published"

    agent.goal = Mock(side_effect=publish)
    result = harness.run(agent)

    assert not result.achieved
    assert result.failed_step == "final_check:1"
    assert result.events[-1] == {
        "kind": "gate", "step": "final_check:1", "attempt": 0,
        "command": "test -e package", "code": 1, "output": "",
    }
    assert not (tmp_path / "extra-verification").exists()
    assert agent.goal.call_count == result.iterations == 1
    assert harness.replay(result.events) == result


def test_global_attempt_cap_verifies_the_last_repair_before_failing():
    harness = Harness(
        Step("prepare", "Prepare the package", "prepared", 3),
        Step("publish", "Publish the package", "published", 3),
        max_attempts=1,
    )
    agent = Ranger(pretty=False)
    agent.gate = Mock(side_effect=[
        _GateResult(1, "missing"), _GateResult(0, ""), _GateResult(1, "missing")
    ])
    agent.goal = Mock(return_value="Prepared")

    result = harness.run(agent)

    assert not result.achieved
    assert result.failed_step == "publish"
    assert result.stop_reason == "max_attempts"
    assert agent.goal.call_count == result.iterations == 1
    assert agent.gate.call_args_list == [call("prepared"), call("prepared"), call("published")]
    assert harness.plan()["max_attempts"] == 1
    assert harness.replay(result.events) == result


def test_zero_attempt_cap_allows_passing_gates_and_final_checks():
    harness = Harness(Step("audit", "Audit", "initial"), final_checks=("final",), max_attempts=0)
    agent = Ranger(pretty=False)
    agent.gate = Mock(return_value=_GateResult(0, ""))
    agent.goal = Mock(side_effect=AssertionError)

    result = harness.run(agent)

    assert result.achieved
    assert result.iterations == 0
    assert agent.gate.call_args_list == [call("initial"), call("final")]
    assert Harness(Step("audit", "Audit", "initial"), max_attempts=10).plan()["max_attempts"] == 3


def test_final_check_names_cannot_collide_with_steps():
    with pytest.raises(ValueError, match="already used by a final check"):
        Harness(Step("final_check:1", "Verify", "true"), final_checks=("true",))


def test_total_timeout_caps_calls_and_replays_deadline(monkeypatch):
    clock = Mock(return_value=100.0)
    monkeypatch.setattr("rangers.harness.monotonic", clock)
    harness = Harness(Step("repair", "Repair the package", "ready"), total_timeout=5)
    agent = Ranger(timeout=8, pretty=False)

    def gate(command, *, timeout):
        assert timeout == 5
        clock.return_value += 2
        return _GateResult(1, "missing")

    def goal(instruction, *, timeout, memory, retries):
        assert timeout == 3
        assert memory is False and retries == 0
        clock.return_value += 3
        raise RangerTimeout("Timed out")

    agent.gate = Mock(side_effect=gate)
    agent.goal = Mock(side_effect=goal)
    result = harness.run(agent)

    assert not result.achieved
    assert result.failed_step == "repair"
    assert result.stop_reason == "total_timeout"
    assert result.iterations == 1
    assert result.events[-1] == {
        "kind": "deadline", "step": "repair", "attempt": 1, "action": "goal", "started": True
    }
    assert agent.gate.call_count == agent.goal.call_count == 1
    assert harness.trace(result)["elapsed_seconds"] == 5
    assert harness.replay(result.events) == result


def test_total_timeout_preserves_a_shorter_worker_timeout(monkeypatch):
    monkeypatch.setattr("rangers.harness.monotonic", lambda: 10.0)
    harness = Harness(Step("repair", "Repair the package", "ready"), total_timeout=10)
    agent = Ranger(timeout=1, pretty=False)
    agent.gate = Mock(return_value=_GateResult(1, "missing"))
    agent.goal = Mock(side_effect=RangerTimeout("Worker timed out"))

    with pytest.raises(RangerTimeout, match="Worker timed out"):
        harness.run(agent)

    agent.gate.assert_called_once_with("ready", timeout=1)
    assert agent.goal.call_args.kwargs["timeout"] == 1


def test_incremental_state_validates_only_submitted_event_and_shares_replay():
    harness = Harness(Step("repair", "Repair the package", "ready"), final_checks=("ready",))
    state = harness.start()
    first = state.next_action()
    assert state.result is None
    with pytest.raises(ValueError, match="Unexpected command"):
        state.advance(dict(first, command="wrong", code=1, output="missing"))
    first["command"] = "modified"
    request = state.next_action()
    assert request["command"] == "ready"
    state.advance(dict(request, code=1, output="missing"))

    request = state.next_action()
    assert request["kind"] == "goal"
    state.advance(dict(request, report="Repaired"))
    state.advance(dict(state.next_action(), code=0, output="ready"))
    final_check = state.next_action()
    assert final_check["step"] == "final_check:1"
    state.advance(dict(final_check, code=0, output="ready"))

    assert state.next_action() is None
    assert state.result.achieved
    assert harness.replay(state.result.events) == state.result
    with pytest.raises(ValueError, match="Unexpected extra"):
        state.advance(dict(final_check, code=0, output="ready"))


def test_external_host_deadline_ends_a_pending_action(monkeypatch):
    clock = Mock(return_value=10.0)
    monkeypatch.setattr("rangers.harness.monotonic", clock)
    harness = Harness(Step("verify", "Verify", "ready"), total_timeout=1)
    state = harness.start()
    assert state.next_action()["kind"] == "gate"
    clock.return_value += 1

    assert state.next_action() is None
    assert state.result.stop_reason == "total_timeout"
    assert state.result.iterations == 0
    assert state.result.events[-1]["started"] is False
    assert harness.replay(state.result.events) == state.result


def test_trace_binds_the_run_to_its_version_and_complete_plan(tmp_path):
    harness = Harness(Step("verify", "Verify", "true"), final_checks=("true",))
    result = harness.run(Ranger(cwd=tmp_path, pretty=False))
    metadata = {"host": {"name": "external"}}
    trace = harness.trace(result, metadata=metadata)
    wire_trace = json.loads(json.dumps(trace))
    assert trace["run_id"] == harness.trace(result)["run_id"]
    assert trace["elapsed_seconds"] >= 0
    metadata["host"]["name"] = "modified"
    assert trace["metadata"]["host"]["name"] == "external"
    replayed = harness.replay_trace(wire_trace)
    assert replayed == result
    assert harness.trace(replayed) == wire_trace

    different = Harness(Step("verify", "Verify", "true", 2), final_checks=("true",))
    assert different.replay(result.events) == result
    with pytest.raises(ValueError, match="plan does not match"):
        different.trace(result)
    with pytest.raises(ValueError, match="plan does not match"):
        different.replay_trace(wire_trace)
    with pytest.raises(ValueError, match="schema version"):
        harness.replay_trace(dict(wire_trace, schema_version=True))
    wire_trace["plan"]["max_attempts"] = 3.0
    with pytest.raises(ValueError, match="plan does not match"):
        harness.replay_trace(wire_trace)


@pytest.mark.parametrize("options", [
    {"total_timeout": 0}, {"total_timeout": float("nan")}, {"total_timeout": True},
    {"max_attempts": -1}, {"max_attempts": True}, {"final_checks": "true"},
    {"final_checks": ("   ",)},
])
def test_runtime_rejects_invalid_checks_and_limits(options):
    with pytest.raises(ValueError):
        Harness(Step("verify", "Verify", "true"), **options)
