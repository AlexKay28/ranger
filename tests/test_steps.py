"""Issue #92: programmable, bounded verification steps over Ranger.

`Step`/`Harness` pins, all offline (every spawn seam mocked, like the
rest of the suite):

- the DEFINITION gate: bad types, empty names, non-callable gates and
  negative/bool budgets refuse at construction — before any gate or
  agent call;
- the execution contract: gate first, a green gate passing at ZERO
  agent calls, red-gate evidence riding the goal prompt UNTRUSTED,
  re-checks after every attempt, the first exhausted step (including
  the gate-only max_iter=0 shape) stopping the harness with every
  downstream step skipped, exceptions propagating;
- `plan()` JSON-safety and the max-goal-calls pricing;
- the pinned goal-call shape: memory-free, session-free, retries off.
"""

import json
import subprocess
from dataclasses import FrozenInstanceError
from functools import partial
from types import SimpleNamespace
from unittest import mock

import pytest

from ranger import Harness, Ranger, RangerError, Step
from ranger._steps import gate_evidence

from _fakes import AgentPopenFake, FakePopen

SYNC_SPAWN = "ranger._engine._Popen"
GATE_SPAWN = "ranger.subprocess.Popen"

#: the frozen UNTRUSTED framing — pinned so the evidence phrasing
#: cannot drift into a trust claim
UNTRUSTED = "UNTRUSTED evidence"


class RecordingAgent:
    """Duck-typed Ranger: records every do() prompt + run options."""

    def __init__(self, report="fixed it"):
        self.calls = []            # (prompt, ov) per goal call
        self.report = report

    def do(self, prompt, **ov):
        self.calls.append((prompt, ov))
        return self.report


class ScriptedGate:
    """A step gate replaying (rc, output) pairs in order, counting
    every evaluation so a test can prove a skipped step's gate never
    ran."""

    def __init__(self, *returns):
        self.returns = list(returns)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.returns.pop(0)


def red_gate(rc=2, output="2 tests failed"):
    """A red (rc, output) gate pair, the evidence-carrying shape."""
    return (rc, output)


def gate_proc(rc, out=""):
    """A mocked finished shell proc for the gate() seam."""
    proc = mock.Mock()
    proc.pid = 99
    proc.returncode = rc
    proc.communicate = mock.Mock(return_value=(out, ""))
    return proc


# ------------------------------------------------------------------ #
# definition validation — everything refuses BEFORE execution

@pytest.mark.parametrize("bad_name", ["", "   ", 7, None])
def test_step_refuses_bad_names(bad_name):
    with pytest.raises(ValueError, match="step name"):
        Step(bad_name, "goal", lambda: True, max_iter=1)


def test_step_refuses_empty_instruction():
    with pytest.raises(ValueError, match="instruction"):
        Step("tests", "  ", lambda: True, max_iter=1)


def test_step_refuses_non_callable_gate():
    with pytest.raises(TypeError, match="gate must be callable"):
        Step("tests", "goal", "pytest -q", max_iter=1)


@pytest.mark.parametrize("bad_budget", [-1, 1.5, True, "3", None])
def test_step_refuses_bad_max_iter(bad_budget):
    with pytest.raises(ValueError, match="max_iter"):
        Step("tests", "goal", lambda: True, max_iter=bad_budget)


def test_step_is_immutable():
    step = Step("tests", "goal", lambda: True, max_iter=1)
    with pytest.raises(FrozenInstanceError):
        step.max_iter = 5


def test_harness_refuses_empty_and_non_step_args():
    with pytest.raises(ValueError, match="at least one Step"):
        Harness()
    with pytest.raises(TypeError, match="Step instances"):
        Harness(("not", "a step"))


def test_harness_refuses_duplicate_names():
    one = Step("tests", "goal", lambda: True, max_iter=1)
    two = Step("tests", "another goal", lambda: True, max_iter=1)
    with pytest.raises(ValueError, match="duplicate step name 'tests'"):
        Harness(one, two)


# ------------------------------------------------------------------ #
# plan(): JSON-safe, ordered, priced before any run

def test_plan_is_json_safe_ordered_and_priced():
    first = Step("lint", "clear every lint error", lambda: True, max_iter=2)
    second = Step("tests", "make tests green", lambda: True, max_iter=3)
    plan = Harness(first, second).plan()
    assert json.loads(json.dumps(plan)) == plan          # round-trips
    assert [s["name"] for s in plan["steps"]] == ["lint", "tests"]
    assert plan["steps"][0]["max_iter"] == 2
    assert plan["max_goal_calls"] == 5                    # sum of budgets
    types = {type(v).__name__ for s in plan["steps"] for v in s.values()}
    assert types <= {"str", "int"}                        # no objects leak


def test_gate_only_step_prices_zero_goal_calls():
    step = Step("check", "already-done work", lambda: True, max_iter=0)
    assert Harness(step).plan()["max_goal_calls"] == 0


def test_plan_reflects_the_real_step_order():
    first = Step("one", "a", lambda: True, max_iter=1)
    second = Step("two", "b", lambda: True, max_iter=1)
    assert Harness(first, second).steps == (first, second)


# ------------------------------------------------------------------ #
# execution semantics

def test_green_pre_gate_passes_at_zero_agent_calls():
    """The issue's headline acceptance: a passing check costs NOTHING
    — no harness CLI spawn, nothing on the costs ledger."""
    agent = Ranger(cwd=".")
    fake = SimpleNamespace(runs=[], kws=[])
    harness = Harness(Step(
        "green", "already satisfied", lambda: agent.gate("true"),
        max_iter=3))
    with mock.patch(GATE_SPAWN, return_value=gate_proc(0)), \
            mock.patch(SYNC_SPAWN, side_effect=partial(AgentPopenFake,
                                                       fake)):
        result = harness.run(agent)
    assert result["steps"][0]["status"] == "passed"
    assert result["steps"][0]["attempts"] == 0
    assert result["completed"] is True
    assert fake.runs == []                     # nothing ever spawned
    assert agent.costs["calls"] == 0           # nothing ever paid


def test_red_gate_drives_memoryless_retry_free_goal_call():
    gate = ScriptedGate(red_gate(), red_gate(), True)
    agent = RecordingAgent()
    step = Step("tests", "make tests green", gate, max_iter=3)
    result = Harness(step).run(agent)
    prompt, ov = agent.calls[0]
    assert ov == {"memory": False, "session": None, "retries": 0}
    assert result["steps"][0]["status"] == "achieved"
    assert result["steps"][0]["attempts"] == 2
    assert result["completed"] is True


def test_gate_rc_and_output_ride_the_prompt_untrusted():
    gate = ScriptedGate((2, "2 tests failed: test_parse"), True)
    agent = RecordingAgent()
    Harness(Step("tests", "make tests green", gate,
                 max_iter=1)).run(agent)
    prompt = agent.calls[0][0]
    assert "exit code 2" in prompt
    assert "2 tests failed: test_parse" in prompt
    assert UNTRUSTED in prompt
    assert "make tests green" in prompt      # complete instruction rides


def test_gate_rechecked_after_each_attempt_with_fresh_evidence():
    gate = ScriptedGate((1, "first failure"), (1, "second failure"),
                        True)
    agent = RecordingAgent()
    Harness(Step("tests", "make tests green", gate,
                 max_iter=3)).run(agent)
    assert len(agent.calls) == 2            # one call per red re-check
    assert "first failure" in agent.calls[0][0]
    assert "second failure" in agent.calls[1][0]   # latest gate evidence


def test_exhausted_budget_stops_and_skips_downstream():
    upstream_gate = ScriptedGate(red_gate(), red_gate(),
                                 red_gate())               # stays red
    downstream_gate = ScriptedGate(True)
    agent = RecordingAgent()
    harness = Harness(
        Step("tests", "make tests green", upstream_gate, max_iter=2),
        Step("ship", "tag the release", downstream_gate, max_iter=1),
    )
    result = harness.run(agent)
    assert result["completed"] is False
    assert result["failed_step"] == "tests"
    statuses = [s["status"] for s in result["steps"]]
    assert statuses == ["exhausted", "skipped"]
    assert result["steps"][0]["attempts"] == 2
    assert len(agent.calls) == 2            # only the exhausted budget
    assert downstream_gate.calls == 0       # skipped gate never ran


def test_zero_budget_step_is_gate_only():
    gate = ScriptedGate(red_gate())
    agent = RecordingAgent()
    step = Step("check", "verify the state", gate, max_iter=0)
    result = Harness(step).run(agent)
    assert result["completed"] is False
    assert result["steps"][0]["status"] == "exhausted"
    assert result["steps"][0]["attempts"] == 0
    assert agent.calls == []                 # no goal call ever spent


def test_gate_exception_propagates_with_no_result():
    def exploding_gate():
        raise RuntimeError("gate tooling broke")

    agent = RecordingAgent()
    harness = Harness(Step("tests", "goal", exploding_gate, max_iter=2))
    with pytest.raises(RuntimeError, match="gate tooling broke"):
        harness.run(agent)
    assert agent.calls == []


def test_agent_exception_propagates():
    class BrokenAgent(RecordingAgent):
        def do(self, prompt, **ov):
            super().do(prompt, **ov)
            raise RangerError("backend down")

    gate = ScriptedGate(red_gate())
    agent = BrokenAgent()
    harness = Harness(Step("tests", "goal", gate, max_iter=2))
    with pytest.raises(RangerError, match="backend down"):
        harness.run(agent)
    assert len(agent.calls) == 1            # died on the first attempt


def test_run_refuses_unknown_and_pinned_run_options():
    step = Step("tests", "goal", lambda: True, max_iter=1)
    harness = Harness(step)
    with pytest.raises(ValueError, match="unknown run option"):
        harness.run(RecordingAgent(), stupid_key=1)
    for pinned in ("memory", "session", "retries"):
        with pytest.raises(ValueError, match="pins memory"):
            harness.run(RecordingAgent(), **{pinned: None})


# ------------------------------------------------------------------ #
# gate conventions + timeout feedback

def test_gate_evidence_accepts_the_reused_conventions():
    assert gate_evidence(True) == (0, "")
    assert gate_evidence(False) == (1, "")

    class WithAttrs:
        rc, output = 3, "compile failed"

    assert gate_evidence(WithAttrs()) == (3, "compile failed")
    assert gate_evidence((False, "gate timed out after 1s")) == \
        (1, "gate timed out after 1s")


@pytest.mark.parametrize("garbage", [42, "ok", (1, 2, 3), (None, "x")])
def test_gate_evidence_refuses_unparseable_shapes(garbage):
    with pytest.raises(ValueError, match="gate"):
        gate_evidence(garbage)


def test_timeout_feedback_flows_into_the_goal_prompt():
    """A gate timeout is honest feedback: the real `_gate_ev` timeout
    message rides the next goal prompt as UNTRUSTED evidence — never
    silently dropped."""
    real = Ranger(cwd=".")
    hung = FakePopen(
        communicate_exc=subprocess.TimeoutExpired(cmd="slow", timeout=1))
    still_red = gate_proc(1, "still failing")
    step = Step("slow", "make the slow check pass",
                lambda: real._gate_ev("sleep 30", timeout=1), max_iter=1)
    caller = RecordingAgent()
    with mock.patch(GATE_SPAWN, side_effect=[hung, still_red]):
        result = Harness(step).run(caller)
    prompt = caller.calls[0][0]
    assert "gate timed out after 1s" in prompt
    assert UNTRUSTED in prompt
    assert result["steps"][0]["status"] == "exhausted"
    assert result["steps"][0]["attempts"] == 1


def test_pinned_goal_call_options_survive_the_real_ranger_seam():
    """The full contract over a REAL Ranger: a red (rc, output) gate
    spends one memory-free, session-free, retry-free `do()` through
    the engine's own option seam, then the re-check flips green."""
    agent = Ranger(cwd=".")
    fake = SimpleNamespace(runs=[], kws=[])
    gate = ScriptedGate((1, "missing file"), True)
    step = Step("state", "create the file the check wants", gate,
                max_iter=1)
    with mock.patch(SYNC_SPAWN, side_effect=partial(AgentPopenFake,
                                                   fake)):
        result = Harness(step).run(agent)
    assert result["steps"][0]["status"] == "achieved"
    assert result["steps"][0]["attempts"] == 1
    assert len(fake.runs) == 1                    # exactly one goal call
    assert result["completed"] is True
