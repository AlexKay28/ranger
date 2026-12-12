"""Accounting and model-transfer contracts, entirely offline."""

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from rangers import (
    Agent, Budget, Goal, Harness, Pricing, RangerHarnessError, ScriptedBackend,
    Step, evaluate, optimize,
)


def test_strategy_and_system_are_separate_from_private_log(tmp_path):
    log = tmp_path / "records.jsonl"

    def write(prompt):
        assert prompt.startswith("private agent instructions")
        assert "private method" in prompt and "private goal" in prompt
        (tmp_path / "done").touch()
        return "private report"

    agent = Agent("TERRA", system="private agent instructions", backend=ScriptedBackend([write]),
                  cwd=tmp_path, estimated_call_usd=0.25)
    harness = Harness(budget=Budget(max_attempts=1), version="v1", strategy="private method")
    goal = Goal("private goal", ["test -e done"])
    result = harness.run(agent, goal, log_path=log)
    assert result and result.attempts == 1 and result.cost_usd == 0.25
    assert result.metrics.cost_source == "estimated" and result.metrics.model_calls == 0
    assert result.duration >= 0 and result.metrics.gate_calls == 3
    assert result.metrics.agent["model"] == "TERRA" and result.metrics.version == "v1"
    assert result.metrics.actions[1]["prompt_chars"] == len(agent.backend.prompts[0])
    assert len(result.failures) == 1 and result.failures[0]["code"] == 1
    trace = json.loads(json.dumps(result.trace))
    restored = harness.for_goal(goal).replay_trace(trace)
    assert restored.metrics == result.metrics and restored.cost_usd == 0.25
    green = harness.run(agent, goal, log_path=log)
    assert green and green.attempts == 0 and green.cost_usd == 0
    assert green.metrics.run_id != result.metrics.run_id
    assert "private" not in log.read_text()
    assert [json.loads(line)["goal_calls"] for line in log.read_text().splitlines()] == [1, 0]


def test_cost_cap_preserves_last_gate_and_denies_another_dispatch(tmp_path):
    agent = Agent("worker", backend=ScriptedBackend(["one", "two", "three"]), cwd=tmp_path,
                  estimated_call_usd=0.04)
    harness = Harness(Step("test", "repair", "false", 5),
                      budget=Budget(max_attempts=5, max_cost=0.20, max_call_cost=0.1))
    result = harness.run(agent)
    assert not result and result.stop_reason == "max_cost"
    assert result.metrics.budget_debit_usd == 0.2 and result.cost_usd == 0.08
    assert result.metrics.gate_calls == 3 and result.metrics.retries == 1
    assert len(agent.backend.prompts) == result.iterations == 2
    assert harness.replay_trace(result.trace) == result
    with pytest.raises(ValueError):
        harness.start()


def test_expense_and_failure_metrics_survive_backend_exceptions(tmp_path):
    log = tmp_path / "metrics.jsonl"
    harness = Harness(Step("test", "repair", "false"))
    agent = Agent("TERRA", backend=ScriptedBackend([]), estimated_call_usd=0.07)
    with pytest.raises(RangerHarnessError) as caught:
        harness.run(agent, log_path=log)
    assert caught.value.metrics.achieved is False
    assert json.loads(log.read_text())["cost_usd"] == 0.07
    assert caught.value.metrics.actions[-1]["error"] == "RangerHarnessError"


def test_codex_prices_cached_input_once_and_records_reasoning(tmp_path):
    output = '\n'.join(json.dumps(event) for event in [
        {"type": "item.completed", "item": {"type": "command_execution"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "fixed"}},
        {"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 200,
                                              "output_tokens": 500, "reasoning_tokens": 100}},
    ])
    agent = Agent("terra", backend="codex", pricing=Pricing(input=2, output=4, cached_input=1),
                  cwd=tmp_path)
    with patch("rangers._run_contained", return_value=subprocess.CompletedProcess([], 0, output, "")):
        result = Harness(Step("test", "repair", "false", 1)).run(agent)
    assert result.cost_usd == pytest.approx(0.0038)
    assert result.tokens["reasoning_tokens"] == 100
    assert result.metrics.cost_source == "estimated" and result.metrics.tool_calls == 1
    assert result.metrics.model_calls is None


def test_opencode_uses_reported_cost_and_aggregates_steps():
    finish = {"part": {"type": "step-finish", "cost": 0.03,
                       "tokens": {"input": 100, "cache": {"read": 20, "write": 5},
                                  "output": 30, "reasoning": 1}}}
    output = '\n'.join(json.dumps(event) for event in [
        finish, finish, {"part": {"type": "text", "text": "done"}},
    ])
    agent = Agent("terra", estimated_call_usd=1)
    with patch("rangers._run_contained", return_value=subprocess.CompletedProcess([], 0, output, "")):
        result = Harness(Step("test", "repair", "false", 1)).run(agent)
    assert result.cost_usd == 0.06 and result.metrics.cost_source == "reported"
    assert result.tokens == {"input_tokens": 250, "output_tokens": 60,
                             "cached_input_tokens": 40, "reasoning_tokens": 2}


def test_missing_cost_stays_unknown_and_cannot_win():
    tasks = {"t": {"instruction": "write", "verify": lambda path: True}}
    report = evaluate({"unknown": lambda task: {}, "estimated": lambda task: {"cost_usd": 1}}, tasks)
    assert report.summaries["unknown"].cost_per_success is None
    assert report.best().name == "estimated"
    assert report.best(reported_only=True) is None


def test_unpriced_worker_cannot_exceed_reservation():
    output = '{"part":{"type":"text","text":"done"}}'
    agent = Agent("terra")
    plan = Harness(Step("test", "repair", "false", 3),
                   budget=Budget(max_cost=0.1, max_call_cost=0.1))
    with patch("rangers._run_contained", return_value=subprocess.CompletedProcess([], 0, output, "")):
        result = plan.run(agent)
    assert result.cost_usd is None and result.metrics.cost_source == "unavailable"
    assert result.stop_reason == "max_cost" and result.iterations == 1


def test_failed_calls_count_in_cost_per_success():
    tasks = {name: {"instruction": "write", "verify": lambda path: (path / "done").exists()}
             for name in ("yes", "no")}

    def run(task):
        if task.name == "yes":
            (task.cwd / "done").touch()
        return {"cost_usd": 0.3, "cost_source": "reported"}

    report = evaluate({"test": run}, tasks, repetitions=2)
    assert report.best() is None
    best = report.best(min_success_rate=0.5, reported_only=True)
    assert best.cost_per_success == 0.6
    assert best.passes == 2 and best.runs == 4
    assert len(report.feedback()["cases"]) == 2


def test_holdout_cannot_affect_selection_or_proposals():
    baseline = Harness(budget=Budget(max_attempts=1))
    tasks = {"dev": {"instruction": "write", "checks": ["false"], "verify": lambda path: False}}
    holdout = {"hidden": {"instruction": "write", "checks": ["false"], "verify": lambda path: False}}

    def propose(feedback):
        assert "hidden" not in json.dumps(feedback)
        feedback["summaries"].clear()
        return {"alternative": baseline}

    report = optimize({"base": baseline}, agents={"worker": lambda cwd: Agent(
        "worker", backend=ScriptedBackend(["done"]))}, tasks=tasks, holdout=holdout, propose=propose)
    assert not report and report.selected is None and report.holdout is None
    assert len(report.development.summaries) == 2
    with pytest.raises(ValueError, match="distinct"):
        optimize({"base": baseline}, agents={"worker": Agent("model")}, tasks=tasks,
                 holdout=tasks, propose=propose)


def test_selection_does_not_hide_holdout_failure():
    def case(passed):
        return {"instruction": "generate", "checks": ["true"], "verify": lambda cwd: passed}

    report = optimize({"base": Harness(budget=Budget())}, agents={"worker": Agent("model")},
                      tasks={"dev": case(True)}, holdout={"unseen": case(False)},
                      propose=lambda feedback: {}, rounds=0)
    assert report.selected.name == "base/worker" and not report
    assert report.holdout.summaries["base/worker"].failures == 1


@pytest.mark.parametrize("options", [
    {"max_cost": 1}, {"max_cost": -1, "max_call_cost": 1}, {"max_call_cost": 0.1},
    {"max_attempts": True}, {"max_seconds": float("inf")}, {"max_seconds": 0},
])
def test_bad_budgets_are_rejected(options):
    with pytest.raises(ValueError):
        Budget(**options)


def test_transfer_example():
    result = subprocess.run([sys.executable, "-m", "examples.harness_transfer"],
                            cwd=Path(__file__).resolve().parents[1], check=True,
                            capture_output=True, timeout=15, text=True)
    assert "baseline/TERRA: 50%" in result.stdout
    assert "Selected guided/TERRA, holdout passed=True" in result.stdout


def test_reported_overrun_is_visible_and_ineligible_for_selection():
    output = '\n'.join(json.dumps(event) for event in [
        {"part": {"type": "step-finish", "cost": 0.30}},
        {"part": {"type": "text", "text": "done"}},
    ])
    budget = Budget(max_cost=0.1, max_call_cost=0.1)
    tasks = {"test": {"instruction": "write", "checks": ["test -e done"],
                      "verify": lambda path: (path / "done").exists()}}

    def run(cmd, **kwargs):
        (Path(kwargs["cwd"]) / "done").touch()
        return subprocess.CompletedProcess(cmd, 0, output, "")

    with patch("rangers._run_contained", side_effect=run):
        report = evaluate({"fix": Harness(budget=budget)}, tasks, agents={"fast": Agent("terra")})
    assert report.runs[0].passed and report.runs[0].metrics.over_budget
    assert report.best() is None


def test_known_estimate_above_cap_blocks_first_dispatch():
    backend = ScriptedBackend(["should never run"])
    agent = Agent("worker", backend=backend, estimated_call_usd=1)
    pipeline = Harness(budget=Budget(max_cost=0.1, max_call_cost=0.1))
    result = pipeline.run(agent, Goal("fix", ["false"]))
    assert not result and result.stop_reason == "max_cost"
    assert result.cost_usd == 0 and result.iterations == 0 and backend.prompts == []
