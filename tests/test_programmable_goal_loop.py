"""The small goal and bounded verification loop interface."""

import shlex
import sys
from unittest.mock import Mock, call, patch

import pytest

from rangers import Ranger
from rangers import _GateResult


def test_goal_sends_instruction_and_overrides():
    agent = Ranger()
    agent._run = Mock(return_value="done")
    assert agent.goal("fix it", timeout=12) == "done"
    agent._run.assert_called_once_with("fix it", label="goal", timeout=12)


def test_loop_checks_first_and_passes_failure_to_next_attempt():
    agent = Ranger()
    agent.gate = Mock(side_effect=[_GateResult(1, "broken"), _GateResult(0, "ok")])
    agent.goal = Mock(return_value="fixed")
    result = agent.loop("fix it", "test command", max_iter=2, timeout=10)
    assert (result.achieved, result.iterations, result.reports) == (True, 1, ["fixed"])
    assert "broken" in agent.goal.call_args.args[0]
    assert agent.goal.call_args.kwargs == {"timeout": 10}


def test_loop_already_green_and_exhausted():
    agent = Ranger()
    agent.gate = Mock(return_value=_GateResult(0, "ok"))
    agent.goal = Mock()
    assert agent.loop("fix it", "true").iterations == 0
    agent.goal.assert_not_called()
    agent.gate = Mock(return_value=_GateResult(1, "still broken"))
    result = agent.loop("fix it", "false", max_iter=2)
    assert not result.achieved and result.iterations == 2
    assert result.output == "still broken"


@pytest.mark.parametrize("budget", [-1, True, 1.5])
def test_loop_rejects_invalid_budget(budget):
    with pytest.raises(ValueError):
        Ranger().loop("fix it", "true", max_iter=budget)


@pytest.mark.parametrize("override, error", [
    ({"modle": "typo"}, TypeError),
    ({"timeout": 0}, ValueError),
    ({"retries": -1}, ValueError),
    ({"backend": "missing"}, TypeError),
    ({"effort": "extreme"}, TypeError),
])
@pytest.mark.parametrize("max_iter", [0, 3])
def test_loop_rejects_invalid_options_before_running_gate(override, error, max_iter):
    agent = Ranger()
    agent.gate = Mock(return_value=_GateResult(0, "ok"))
    with pytest.raises(error):
        agent.loop("fix it", "true", max_iter=max_iter, **override)
    agent.gate.assert_not_called()


@pytest.mark.parametrize("override, expected", [({"timeout": 10}, 10), ({}, 42)])
def test_loop_uses_per_call_timeout(override, expected):
    agent = Ranger(timeout=42)
    agent.goal = Mock(return_value="fixed")
    failed = Mock(returncode=1)
    failed.communicate.return_value = ("broken", "")
    passed = Mock(returncode=0)
    passed.communicate.return_value = ("ok", "")
    with patch("rangers.subprocess.Popen", side_effect=[failed, passed]):
        result = agent.loop("fix it", "test command", **override)

    assert result.achieved and result.iterations == 1
    assert failed.communicate.call_args == call(timeout=expected)
    assert passed.communicate.call_args == call(timeout=expected)


def test_loop_passes_real_timed_out_gate_output_to_goal():
    agent = Ranger(timeout=0.3)
    agent.goal = Mock(return_value="attempted")
    script = "import sys, time; print('diagnostic', flush=True); time.sleep(5)"
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"

    result = agent.loop("fix it", command, max_iter=1)

    assert not result.achieved
    assert "diagnostic" in agent.goal.call_args.args[0]
    assert "diagnostic" in result.output


def test_loop_retains_timeout_message_after_long_gate_output():
    agent = Ranger(timeout=0.3)
    agent.goal = Mock(return_value="attempted")
    script = "import time; print('x' * 5000, flush=True); time.sleep(5)"
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"

    result = agent.loop("fix it", command, max_iter=1)

    assert result.code is None
    assert "timed out after 0.3s" in result.output
    assert "timed out after 0.3s" in agent.goal.call_args.args[0]


@pytest.mark.parametrize("override, expected", [
    ({"RANGER_LOOP_ENV_TEST": "override"}, "override"),
    (None, "inherited"),
])
def test_loop_gate_uses_same_per_call_environment_as_goal(monkeypatch, override, expected):
    monkeypatch.setenv("RANGER_LOOP_ENV_TEST", "inherited")
    agent = Ranger(env={"RANGER_LOOP_ENV_TEST": "configured"})
    agent.goal = Mock(return_value="attempted")
    script = "import os, sys; print(os.environ['RANGER_LOOP_ENV_TEST']); sys.exit(1)"
    command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}"

    result = agent.loop("fix it", command, max_iter=1, env=override)

    assert result.output.strip() == expected
    assert expected in agent.goal.call_args.args[0]
    assert agent.goal.call_args.kwargs["env"] is override
