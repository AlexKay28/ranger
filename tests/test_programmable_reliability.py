"""Focused reliability regressions."""

import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

import rangers as ranger
from rangers import Ranger, RangerError, RangerHarnessError, RangerTimeout


def _run_result(stdout="", stderr="", returncode=0):
    result = mock.Mock()
    result.stdout = stdout
    result.stderr = stderr
    result.returncode = returncode
    return result


def test_exception_taxonomy():
    """Transport failures retain a useful, catchable Ranger exception type."""
    assert issubclass(RangerTimeout, RangerError)
    assert issubclass(RangerHarnessError, RangerError)

    with mock.patch(
        "rangers._run_contained",
        side_effect=subprocess.TimeoutExpired(cmd="opencode", timeout=1),
    ):
        with pytest.raises(RangerTimeout):
            Ranger(timeout=1).ask("status")

    with mock.patch("rangers._run_contained", side_effect=FileNotFoundError):
        with pytest.raises(RangerHarnessError):
            Ranger().ask("status")


@pytest.mark.skipif(os.name != "posix", reason="process groups require POSIX")
def test_timeout_terminates_descendant_processes(tmp_path):
    """Timeout cleanup reaches a child that outlives its direct parent."""
    child_pid = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"open({str(child_pid)!r}, 'w').write(str(child.pid)); "
        "time.sleep(60)"
    )

    with pytest.raises(subprocess.TimeoutExpired):
        ranger._run_contained(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            start_new_session=True,
            timeout=0.2,
        )

    pid = int(child_pid.read_text())
    deadline = time.monotonic() + 5
    while True:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        if time.monotonic() >= deadline:
            pytest.fail("timed-out harness descendant was not terminated")
        time.sleep(0.05)


def test_retries_survive_transport_failure():
    """A transient spawn error is retried before returning the real answer."""
    with mock.patch(
        "rangers._run_contained",
        side_effect=[OSError("temporary transport failure"), _run_result("recovered")],
    ) as run:
        assert Ranger(retries=1).ask("try again") == "recovered"
    assert run.call_count == 2


def test_missing_cwd_is_not_retried(tmp_path):
    """A configuration error must not consume the transport retry budget."""
    with mock.patch("rangers._run_contained", side_effect=FileNotFoundError) as run:
        with pytest.raises(RangerError, match="agent cwd does not exist"):
            Ranger(cwd=tmp_path / "missing", retries=1).ask("status")
    assert run.call_count == 1


@pytest.mark.parametrize(
    ("kwargs", "option", "value"),
    [
        ({"timeout": 0}, "timeout", 0),
        ({"timeout": -1}, "timeout", -1),
        ({"retries": -1}, "retries", -1),
        ({"memory_budget": -1}, "memory_budget", -1),
    ],
)
def test_invalid_configuration_explains_how_to_fix_it(kwargs, option, value):
    with pytest.raises(ValueError, match=rf"{option}.*{value!r}.*Pass a valid"):
        Ranger(**kwargs)


def test_per_call_invalid_configuration_is_rejected_before_spawn():
    with mock.patch("rangers._run_contained") as run:
        with pytest.raises(ValueError, match="retries.*non-negative integer.*Pass a valid"):
            Ranger().ask("status", retries=-1)
    run.assert_not_called()


def test_logging_emits_per_run(caplog):
    """Every harness invocation logs both its start and its completion."""
    caplog.set_level(logging.DEBUG, logger="ranger")
    with mock.patch("rangers._run_contained", return_value=_run_result("ok")):
        agent = Ranger()
        agent.ask("first")
        agent.ask("second")

    messages = [record.getMessage() for record in caplog.records]
    assert sum(message.startswith("command start:") for message in messages) == 2
    assert sum(message.startswith("command finish:") for message in messages) == 2


def test_env_override_merges_inherited_environment(tmp_path):
    """The child receives inherited secrets plus caller overrides and PWD."""
    with mock.patch.dict(
        os.environ,
        {"RANGER_TEST_SECRET": "inherited", "RANGER_TEST_OVERLAY": "old"},
        clear=True,
    ), mock.patch("rangers._run_contained", return_value=_run_result("ok")) as run:
        Ranger(cwd=tmp_path, env={"RANGER_TEST_OVERLAY": "new"}).ask("inspect env")

    child_env = run.call_args.kwargs["env"]
    assert child_env["RANGER_TEST_SECRET"] == "inherited"
    assert child_env["RANGER_TEST_OVERLAY"] == "new"
    assert child_env["PWD"] == str(tmp_path.resolve())


def test_repr_is_informative(tmp_path):
    representation = repr(Ranger(model="test-model", backend="codex", cwd=tmp_path))

    assert representation.startswith("Ranger(")
    assert "test-model" in representation
    assert "codex" in representation
    assert str(tmp_path.resolve()) in representation


def test_repr_includes_model_and_backend():
    agent = Ranger(model="test-model", backend="codex")

    representation = repr(agent)

    assert "test-model" in representation
    assert "codex" in representation


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="descendant walk needs /proc")
def test_timeout_kills_descendants_that_left_the_process_group(tmp_path):
    """opencode re-sessions its server and tool shells; cleanup must still reach them."""
    pidfile = tmp_path / "pid"
    script = f"setsid sleep 60 & echo $! > {pidfile}; wait"
    with pytest.raises(subprocess.TimeoutExpired):
        ranger._run_contained(["bash", "-c", script], timeout=1, start_new_session=True)
    escaped = int(pidfile.read_text())
    time.sleep(0.2)
    stat = Path(f"/proc/{escaped}/stat")
    assert not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"


def test_opencode_runs_standalone_so_kills_reach_the_agent():
    cmd, _ = ranger._BACKEND_CLASSES["opencode"]().build_cmd(
        {"model": "m", "auto": True, "mode": None, "title": None, "effort": "medium",
         "stats": False}, "hi", [])
    assert cmd[:3] == ["opencode", "run", "--standalone"]


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="descendant walk needs /proc")
def test_descendants_never_returns_processes_we_did_not_start():
    assert ranger._descendants(1) == []  # init has children, but is not ours


@pytest.mark.skipif(not Path("/proc").is_dir(), reason="descendant walk needs /proc")
def test_interrupt_kills_descendants_that_left_the_process_group(tmp_path):
    pidfile = tmp_path / "pid"
    script = f"setsid sleep 60 & echo $! > {pidfile}; wait"
    real_popen = subprocess.Popen

    class InterruptedPopen(real_popen):
        interrupted = False

        def communicate(self, *args, timeout=None, **kwargs):
            if not InterruptedPopen.interrupted:  # the run: wait for the pid, then "Ctrl+C"
                InterruptedPopen.interrupted = True
                while not pidfile.exists() or not pidfile.read_text().strip():
                    time.sleep(0.05)
                raise KeyboardInterrupt
            return super().communicate(*args, timeout=timeout, **kwargs)

    with mock.patch("rangers.subprocess.Popen", InterruptedPopen):
        with pytest.raises(KeyboardInterrupt):
            ranger._run_contained(["bash", "-c", script], timeout=30, start_new_session=True)
    escaped = int(pidfile.read_text())
    time.sleep(0.2)
    stat = Path(f"/proc/{escaped}/stat")
    assert not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"


@pytest.mark.parametrize("reply", [
    "YES, verified\nNO",
    "NO, verified\nYES",
    "YES\n" + "evidence\n" * 12 + "NO",
    "NO verification was performed; cannot answer\nYES",
])
def test_legacy_check_rejects_conflicting_or_unconfident_verdicts(reply):
    with mock.patch("rangers._run_contained", return_value=_run_result(reply)):
        with pytest.raises(RangerError):
            Ranger().check("condition", strict=False)


@pytest.mark.parametrize("reply, error", [
    ("YES, verified\nNO, the tests fail", "contradictory"),
    ("NO, tests fail\nyes: verified", "contradictory"),
    ("Preamble\nYES\nNO — tests fail", "contradictory"),
    ("I cannot verify this\nYES", "unconfident"),
    ("I'm unsure about this\nNO", "unconfident"),
])
def test_legacy_check_rejects_explanatory_conflicts_and_first_line_inability(reply, error):
    with mock.patch("rangers._run_contained", return_value=_run_result(reply)):
        with pytest.raises(RangerError, match=error):
            Ranger().check("condition", strict=False)


@pytest.mark.parametrize("reply, expected", [
    ("YES, verified\nYES, tests pass", True),
    ("NO, tests fail\nNO: verified", False),
    ("Checked the repository\nYES\nNo errors were found", True),
])
def test_legacy_check_keeps_supported_verdicts_and_evidence(reply, expected):
    with mock.patch("rangers._run_contained", return_value=_run_result(reply)):
        assert Ranger().check("condition", strict=False) is expected


@pytest.mark.parametrize("verdict", ["APPROVE but reject this", "APPROVE REJECT"])
def test_review_rejects_extra_text_on_verdict_line(verdict):
    reply = f"VERDICT: {verdict}\nFINDINGS: checked\nCHANGES: fix it"
    with mock.patch("rangers._run_contained", return_value=_run_result(reply)):
        with pytest.raises(RangerError, match="VERDICT"):
            Ranger().review("work")
