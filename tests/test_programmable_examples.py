"""Behavior pinned by the runnable examples."""

import importlib.util
from pathlib import Path


EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def _growth_loop_module():
    spec = importlib.util.spec_from_file_location("growth_loop", EXAMPLES / "growth_loop.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _GateResult:
    def __init__(self, ok: bool, output: str):
        self.ok = ok
        self.output = output

    def __bool__(self) -> bool:
        return self.ok


class _Agent:
    def __init__(self, results: list[_GateResult]):
        self.results = iter(results)
        self.calls = []

    def gate(self, command: str, timeout: float):
        self.calls.append((command, timeout))
        return next(self.results)


def test_growth_loop_always_runs_goal_check_and_full_suite():
    growth_loop = _growth_loop_module()
    agent = _Agent([_GateResult(True, "goal passed"), _GateResult(False, "tests failed")])

    passed, evidence = growth_loop.run_acceptance_checks(agent, "python check_goal.py")

    assert not passed
    assert agent.calls == [
        ("python check_goal.py", 600),
        ("python3 -m pytest -q", 600),
    ]
    assert "goal passed" in evidence
    assert "tests failed" in evidence


def test_growth_loop_runs_full_suite_after_a_failed_goal_check():
    growth_loop = _growth_loop_module()
    agent = _Agent([_GateResult(False, "goal failed"), _GateResult(True, "tests passed")])

    passed, _ = growth_loop.run_acceptance_checks(agent, "python check_goal.py")

    assert not passed
    assert agent.calls == [
        ("python check_goal.py", 600),
        ("python3 -m pytest -q", 600),
    ]


def test_programmable_harness_offline(capsys):
    path = EXAMPLES / "programmable_harness.py"
    spec = importlib.util.spec_from_file_location("programmable_harness", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.main()
    output = capsys.readouterr().out
    assert "budget=1, achieved=False, attempts=1" in output
    assert "budget=2, achieved=True, attempts=2" in output


def test_invoice_examples_run_offline():
    import subprocess
    import sys

    for name, expected in [
        ("verified_invoice", ["Got 475 cents", "Invoice verified", '{"total_cents": 825}']),
        ("approval_queue", ["Awaiting approval invoice 1", "Verified=True, approved calls=1"]),
        ("evaluate_gates", ["exists: 4 false passes, 0 false failures",
                            "verified: 0 false passes, 0 false failures"]),
    ]:
        run = subprocess.run(
            [sys.executable, "-m", "examples." + name], cwd=EXAMPLES.parent,
            capture_output=True, text=True, timeout=10, check=True,
        )
        for fragment in expected:
            assert fragment in run.stdout


def test_one_approval_cannot_authorize_a_retry(tmp_path):
    from unittest.mock import Mock
    from examples.approval_queue import advance
    from examples.verified_invoice import InvoiceWorker, LINES

    goal = Mock(return_value="I finished")
    worker = InvoiceWorker(tmp_path, LINES, goal)
    events = []
    assert advance(worker, events)["attempt"] == 1
    goal.assert_not_called()
    pending = advance(worker, events, approve_one=True)
    assert pending["attempt"] == 2
    assert advance(worker, events) == pending
    goal.assert_called_once_with(events[1]["instruction"], memory=False, retries=0)


def test_control_examples_and_human_approval():
    import subprocess
    import sys

    for args, reply, expected in [
        (["budget_controller"], "", "Stopped on max_attempts after 2 goals"),
        (["regression_guard"], "", "Accepted=False, failed step=final_check:1"),
        (["resume_after_failure"], "", "Verified=True, goals=1"),
        (["verified_extraction"], "", '"owner": "Ada"'),
        (["approval_queue", "--interactive"], "n\n", "No worker call made"),
        (["approval_queue", "--interactive"], "y\n", "Verified=True, approved calls=1"),
    ]:
        completed = subprocess.run(
            [sys.executable, "-m", "examples." + args[0], *args[1:]], cwd=EXAMPLES.parent,
            input=reply, capture_output=True, text=True, timeout=15, check=True,
        )
        assert expected in completed.stdout
        if args[0] == "budget_controller":
            assert "Paused before goal 2 with 2 credits left" in completed.stdout
