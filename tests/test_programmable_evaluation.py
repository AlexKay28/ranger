import json
import subprocess
import sys
from pathlib import Path

import pytest

from rangers import evaluate


REPO = Path(__file__).resolve().parents[1]


def test_evaluate_checks_every_harness_task_and_repetition_in_a_fresh_workspace():
    workspaces = []
    checked = []

    def setup(cwd):
        assert list(cwd.iterdir()) == []
        workspaces.append(cwd)
        (cwd / "input.txt").write_text("hello", encoding="utf-8")

    def case(name):
        def verify(cwd):
            checked.append((name, cwd))
            output = cwd / "output.txt"
            return output.exists() and output.read_text(encoding="utf-8") == name

        return {"instruction": f"Write {name} to the output file", "setup": setup, "verify": verify}

    def one_shot(task):
        assert isinstance(task.cwd, Path)
        assert (task.cwd / "input.txt").read_text(encoding="utf-8") == "hello"
        assert task.instruction == f"Write {task.name} to the output file"
        return {"achieved": True, "iterations": 99}

    def repair(task):
        assert task.check() is False
        (task.cwd / "output.txt").write_text(task.name, encoding="utf-8")
        assert task.check() is True
        return {"goal_calls": 2, "model_calls": 0}

    report = evaluate({"one shot": one_shot, "repair": repair},
                      {name: case(name) for name in ("a", "b")}, repetitions=2)

    assert len(set(workspaces)) == 8
    assert all(not cwd.exists() for cwd in workspaces)
    assert len(checked) == 16
    assert [(r.harness, r.task, r.repetition) for r in report.runs] == [
        (harness, task, repetition)
        for harness in ("one shot", "repair")
        for task in ("a", "b")
        for repetition in (1, 2)
    ]
    assert all(row.elapsed_seconds >= 0 for row in report.runs)
    assert all(row.first_pass is None and not row.passed and row.model_calls is None
               and row.goal_calls is None and row.errors == [] for row in report.runs[:4])
    assert all(row.first_pass is False and row.passed and row.verified
               and row.goal_calls == 2 and row.model_calls == 0 for row in report.runs[4:])
    assert report.summaries["one shot"].success_rate == 0
    assert report.summaries["one shot"].first_pass_rate is None
    assert report.summaries["one shot"].mean_model_calls is None
    assert report.summaries["repair"].success_rate == 1
    assert report.summaries["repair"].first_pass_rate == 0
    assert report.summaries["repair"].mean_goal_calls == 2
    assert report.summaries["repair"].mean_model_calls == 0
    assert json.loads(json.dumps(report, allow_nan=False)) == report


def test_evaluate_preserves_failures_and_is_independent_of_reported_success():
    def no_fixture(cwd):
        raise OSError("fixture unavailable")

    def verify(cwd):
        return (cwd / "answer").is_file()

    def broken_verifier(cwd):
        return "truthy, but not a verification result"

    def run(task):
        assert task.name != "setup fails"
        if task.name == "regresses":
            target = task.cwd / "answer"
            target.touch()
            assert task.check()
            target.unlink()
            return {"achieved": True}
        (task.cwd / "answer").touch()
        if task.name == "runner fails":
            raise RuntimeError("worker stopped")
        return "I failed"

    tasks = {
        "setup fails": {"instruction": "Prepare input", "setup": no_fixture, "verify": verify},
        "runner fails": {"instruction": "Write answer", "verify": verify},
        "verification fails": {"instruction": "Write answer", "verify": broken_verifier},
        "regresses": {"instruction": "Keep the answer", "verify": verify},
        "completed": {"instruction": "Write answer", "verify": verify},
    }
    report = evaluate({"runner": run}, tasks)
    setup, runner, verifier, regression, completed = report.runs
    assert setup.errors == [{"stage": "setup", "type": "OSError", "message": "fixture unavailable"}]
    assert setup.elapsed_seconds is None and setup.verified is None and not setup.passed
    assert runner.errors == [{"stage": "run", "type": "RuntimeError", "message": "worker stopped"}]
    assert runner.verified and not runner.passed
    assert verifier.errors[0]["stage"] == "verify" and verifier.errors[0]["type"] == "TypeError"
    assert verifier.verified is None and not verifier.passed
    assert regression.first_pass and not regression.verified and not regression.passed
    assert completed.verified and completed.passed
    assert report.summaries["runner"].failures == 4
    assert report.summaries["runner"].first_pass_observed == 1
    assert report.summaries["runner"].elapsed_seconds_observed == 4


@pytest.mark.parametrize("repetitions", [True, 0, -1, 1.5])
def test_evaluate_rejects_invalid_repetitions(repetitions):
    with pytest.raises(ValueError, match="positive integer"):
        evaluate({}, {}, repetitions=repetitions)


def test_evaluate_rejects_invalid_tasks_before_running_any_work():
    def unexpected(*args):
        pytest.fail("validation must finish before invoking setup or a harness")

    with pytest.raises(TypeError, match="verify must be callable"):
        evaluate({"runner": unexpected}, {
            "valid": {"instruction": "Do work", "setup": unexpected, "verify": unexpected},
            "invalid": {"instruction": "Do more work"},
        })


def test_evaluation_examples_run_offline():
    runs = {}
    for name in ("compare_harnesses", "model_escalation", "repair_repository"):
        runs[name] = subprocess.run(
            [sys.executable, "-m", "examples." + name], cwd=REPO,
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout

    summaries = json.loads(runs["compare_harnesses"])["summaries"]
    assert summaries["one shot"]["success_rate"] == 0.5
    assert summaries["verify and repair"]["success_rate"] == 1.0
    assert summaries["verify and repair"]["first_pass_rate"] == 0.5
    assert summaries["verify and repair"]["mean_goal_calls"] == 1.5
    assert "Verified=True, fast goals=1, strong goals=0" in runs["model_escalation"]
    assert "Verified=True, fast goals=1, strong goals=1" in runs["model_escalation"]
    assert "blank lines (attempt 0): failed" in runs["repair_repository"]
    assert "regressions (attempt 0): failed" in runs["repair_repository"]
    assert "final verification (attempt 0): passed" in runs["repair_repository"]
    assert "Verified=True, goal calls=2" in runs["repair_repository"]
