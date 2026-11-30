"""Reliability of the exception taxonomy.

RangerTimeout and RangerHarnessError are RangerError subclasses, so the
public API stays backward compatible: `except RangerError` still catches
everything. Transport failures raise RangerHarnessError while
prompt-contract failures (unparseable check() verdicts, missing write()
files) keep raising plain RangerError. All subprocess calls are mocked —
no live harness runs.
"""

import asyncio
import logging
import os
import signal
import subprocess
from contextlib import ExitStack
from unittest import mock

import pytest

import ranger
from ranger import (Ranger, RangerError, RangerHarnessError, RangerTimeout,
                    RangerCapacityError)
from ranger._util import _kill_tree

from _fakes import FakePopen, session_free_environ


def fake_run(stdout: str, stderr: str = "", returncode: int = 0):
    """Fake finished proc: the fields every spawn seam reads plus a
    communicate() that replays them (Popen transport)."""
    return FakePopen(stdout=stdout, stderr=stderr,
                      returncode=returncode)


def fake_popen(returncode=0, pid=4321, communicate=None):
    """Mock Popen for gate() (its own subprocess seam)."""
    p = mock.Mock()
    p.pid = pid
    p.returncode = returncode
    p.communicate = (mock.Mock(side_effect=communicate) if communicate
                     else mock.Mock(return_value=("", "")))
    return p


class TestTaxonomy:
    def test_subclass_relations(self):
        assert issubclass(RangerError, RuntimeError)
        assert issubclass(RangerTimeout, RangerError)
        assert issubclass(RangerHarnessError, RangerError)
        # issue #63: the pre-spawn refusal is a RangerError, but NEVER
        # a harness/transport failure — the retry loops must not see it
        assert issubclass(RangerCapacityError, RangerError)
        assert not issubclass(RangerCapacityError, RangerHarnessError)

    def test_exported_in_all(self):
        for name in ("RangerError", "RangerTimeout", "RangerHarnessError",
                     "RangerCapacityError"):
            assert name in ranger.__all__
            assert getattr(ranger, name) is not None

    def test_catching_base_still_works(self):
        """except RangerError must keep catching subclass raises."""
        agent = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen", side_effect=FileNotFoundError):
            with pytest.raises(RangerError):
                agent.ask("hello")


class TestRepr:
    def test_repr_shows_settings(self):
        agent = Ranger(model="openrouter/example/model-x", backend="opencode", cwd=".")
        r = repr(agent)
        assert "openrouter/example/model-x" in r
        assert "opencode" in r
        assert "memory=True" in r
        assert "cwd=" in r
        assert r.startswith("Ranger(")

    def test_repr_reflects_memory_false_and_cwd_none(self):
        agent = Ranger(memory=False)
        r = repr(agent)
        assert "memory=False" in r
        assert "cwd=None" in r


class TestHarnessFailures:
    def test_missing_cli_raises_harness_error(self):
        agent = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen", side_effect=FileNotFoundError):
            with pytest.raises(RangerHarnessError, match="CLI not found"):
                agent.ask("hello")

    def test_nonzero_exit_raises_harness_error(self):
        agent = Ranger(cwd=".")
        with mock.patch(
            "ranger._engine._Popen",
            return_value=fake_run("", stderr="boom", returncode=3),
        ):
            with pytest.raises(RangerHarnessError, match="exit 3"):
                agent.ask("hello")

    def test_spawn_oserror_raises_harness_error(self):
        agent = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen", side_effect=OSError("no exec")):
            with pytest.raises(RangerHarnessError, match="could not be spawned"):
                agent.ask("hello")

    def test_timeout_raises_ranger_timeout(self):
        agent = Ranger(cwd=".", timeout=5)
        with mock.patch(
            "ranger._engine._Popen",
            side_effect=subprocess.TimeoutExpired(cmd="x", timeout=5),
        ):
            with pytest.raises(RangerTimeout, match="timed out after 5"):
                agent.ask("hello")

    def test_communicate_timeout_kills_the_whole_tree_first(self):
        """#24: a timeout firing INSIDE communicate must kill the child's
        whole session (os.killpg) BEFORE the RangerTimeout raises —
        plain subprocess.run only ever killed the direct child."""
        agent = Ranger(cwd=".", timeout=5, retries=0)
        hung = FakePopen(
            communicate_exc=subprocess.TimeoutExpired(cmd="x", timeout=5))
        with mock.patch("ranger._engine._Popen",
                        return_value=hung) as spawn, \
             mock.patch("ranger._engine.os.killpg") as killpg:
            with pytest.raises(RangerTimeout, match="timed out after 5"):
                agent.ask("hello")
        spawn.assert_called_once()          # the proc WAS spawned, then hung
        killpg.assert_called_once_with(hung.pid, signal.SIGKILL)

    def test_interrupt_kills_tree_and_propagates_ki(self):
        """#24: Ctrl+C mid-communicate — the group dies, the interrupt
        still reaches the caller (never swallowed by containment)."""
        agent = Ranger(cwd=".", timeout=5, retries=0)
        hung = FakePopen(communicate_exc=KeyboardInterrupt())
        with mock.patch("ranger._engine._Popen", return_value=hung), \
             mock.patch("ranger._engine.os.killpg") as killpg:
            with pytest.raises(KeyboardInterrupt):
                agent.ask("hello")
        killpg.assert_called_once_with(hung.pid, signal.SIGKILL)


class TestNoKillpgDegradesToDirectChildKill:
    """Second-pass audit: os.killpg does not exist on Windows — the
    kill-tree paths must degrade honestly to killing the direct child,
    never raise AttributeError and mask the original RangerTimeout /
    KeyboardInterrupt."""

    def test_sync_kill_tree_without_killpg_kills_direct_child(self,
                                                              monkeypatch):
        monkeypatch.delattr(os, "killpg", raising=False)
        hung = FakePopen()
        _kill_tree(hung)          # must not raise AttributeError
        assert hung.kills == 1    # the direct child died instead

    def test_sync_timeout_without_killpg_still_raises_timeout(self,
                                                              monkeypatch):
        # the REAL sync exit path with no killpg: containment degrades,
        # the timeout still surfaces as RangerTimeout
        agent = Ranger(cwd=".", timeout=5, retries=0)
        hung = FakePopen(
            communicate_exc=subprocess.TimeoutExpired(cmd="x", timeout=5))
        monkeypatch.delattr(os, "killpg", raising=False)
        with mock.patch("ranger._engine._Popen", return_value=hung):
            with pytest.raises(RangerTimeout, match="timed out after 5"):
                agent.ask("hello")
        assert hung.kills == 1        # degraded blast hit the direct child
        assert hung.communicate_calls  # the child was reaped too

    def test_async_kill_without_killpg_kills_direct_child(self, monkeypatch):
        monkeypatch.delattr(os, "killpg", raising=False)
        agent = Ranger(cwd=".")

        class FakeAsyncProc:
            pid = 4242

            def __init__(self):
                self.kills = 0

            def kill(self):
                self.kills += 1

            async def wait(self):
                return 0

        proc = FakeAsyncProc()
        asyncio.run(agent._kill_async(proc))   # must not raise AttributeError
        assert proc.kills == 1


class TestContractFailuresStayPlain:
    def test_unparseable_check_verdict_is_plain_ranger_error(self):
        agent = Ranger(cwd=".")
        with mock.patch(
            "ranger._engine._Popen", return_value=fake_run("Probably fine?")
        ):
            with pytest.raises(RangerError, match="YES/NO") as exc_info:
                agent.check("all tests pass")
        # plain contract failure: not a timeout, not a harness failure
        assert not isinstance(exc_info.value, RangerTimeout)
        assert not isinstance(exc_info.value, RangerHarnessError)


class TestSchemaDriftGuard:
    """Issue #32: a harness whose event schema drifted must be refused
    loudly, never silently answered with "". The guard fires ONLY for
    opencode JSON mode (stats=True → --format json): non-empty stdout,
    exit 0, and a parser that recognized zero text parts AND no session
    id. Everything else is untouched."""

    # real-looking event lines, but a schema the parser does not know
    DRIFT = ('{"kind":"session.begin","sid":"s_123"}\n'
             '{"event":"assistant_chunk","delta":"hello world"}\n')

    # the frozen known shape (byte-identical happy path)
    VALID = ('{"sessionID":"ses_x","part":{"type":"text",'
             '"text":"all fine"}}\n')

    def test_drifted_jsonl_raises_with_clipped_tail(self):
        agent = Ranger(cwd=".", stats=True)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.DRIFT)):
            with pytest.raises(RangerHarnessError,
                               match="no parseable output") as exc:
                agent.ask("hello")
        msg = str(exc.value)
        assert "schema drift" in msg
        assert '"kind":"session.begin"' in msg      # clipped raw tail rides

    def test_valid_events_stay_byte_identical(self):
        agent = Ranger(cwd=".", stats=True)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.VALID)):
            assert agent.ask("hello") == "all fine"
        assert agent.last["session"] == "ses_x"

    def test_session_without_text_parts_is_a_legal_empty_answer(self):
        """Recognized session + zero parts = the model chose to answer
        nothing — NOT drift; the line the fix draws is recognition
        (session id seen), not answer length."""
        recognized = ('{"sessionID":"ses_y",'
                      '"part":{"type":"file","path":"x.py"}}\n')
        agent = Ranger(cwd=".", stats=True, memory=False)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(recognized)):
            assert agent.ask("hello") == ""

    def test_empty_stdout_success_stays_legal(self):
        agent = Ranger(cwd=".", stats=True, memory=False)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("")):
            assert agent.ask("hello") == ""

    def test_text_passthrough_backends_never_raise(self):
        """pi/claude stdout IS the answer — weird text is returned as-is
        even in stats mode; the guard knows nothing of them."""
        for backend in ("pi", "claude"):
            agent = Ranger(backend=backend, cwd=".", stats=True)
            noise = "spurious € nonsense :: 42\n"
            with mock.patch("ranger._engine._Popen",
                            return_value=fake_run(noise)):
                assert agent.ask("hello") == noise.strip()

    def test_nonzero_exit_keeps_its_own_error_shape(self):
        agent = Ranger(cwd=".", stats=True, retries=0)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.DRIFT, stderr="boom",
                                              returncode=3)):
            with pytest.raises(RangerHarnessError,
                               match=r"run failed \(exit 3\)"):
                agent.ask("hello")

    def test_drift_retries_like_other_harness_failures_then_recovers(self):
        """Same transport classification as a nonzero exit: a drift is
        a retryable harness failure, and a later valid stream recovers."""
        agent = Ranger(cwd=".", stats=True, retries=1, memory=False)
        outcomes = [
            fake_run(self.DRIFT),
            fake_run(self.VALID),
        ]
        with mock.patch("ranger._engine._Popen", side_effect=outcomes):
            assert agent.ask("hello") == "all fine"

    def test_drift_exhausting_retries_still_raises(self):
        agent = Ranger(cwd=".", stats=True, retries=1)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run(self.DRIFT)] * 2) as spawn:
            with pytest.raises(RangerHarnessError, match="no parseable"):
                agent.ask("hello")
        assert spawn.call_count == 2          # 1 attempt + 1 retry

    def test_stats_off_is_passthrough_and_never_raises(self):
        """Without stats there is no --format json: stdout is the
        answer, drift-shaped or not."""
        agent = Ranger(cwd=".", stats=False)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.DRIFT)):
            assert agent.ask("hello") == self.DRIFT.strip()


class TestCodexSchemaDriftGuard:
    """Issue #32 extended (audit fix): codex ALWAYS answers from an
    event stream (--json even without stats), so a format drift would
    silently answer "" everywhere. The guard fires on non-empty stdout
    where the scan recognized NO text, NO thread id and NO usage —
    noise around any recognized event stays legal, matching codex's
    documented "non-JSON noise is never fatal" line."""

    # event kinds the codex scanner does not know
    DRIFT = ('{"kind":"session.begin","sid":"c_123"}\n'
             '{"event":"assistant_chunk","delta":"hello world"}\n')

    # the frozen known codex event shapes (byte-identical happy path)
    VALID = ('{"type":"thread.started","thread_id":"th_9"}\n'
             '{"type":"item.completed","item":{"type":"agent_message",'
             '"text":"all fine"}}\n'
             '{"type":"turn.completed","usage":{"input_tokens":1,'
             '"output_tokens":2}}\n')

    # non-JSON noise AROUND a recognized event: never fatal
    NOISY = ('some banner line\n'
             '{"type":"thread.started","thread_id":"th_7"}\n'
             'progress: 50%\n'
             '{"type":"item.completed","item":{"type":"agent_message",'
             '"text":"noisy but answered"}}\n')

    def test_drifted_events_raise_with_clipped_tail(self):
        agent = Ranger(model="m", backend="codex", cwd=".", memory=False)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.DRIFT)):
            with pytest.raises(RangerHarnessError,
                               match="no parseable output") as exc:
                agent.ask("hello")
        msg = str(exc.value)
        assert "codex returned no parseable output events" in msg
        assert "schema drift" in msg
        assert '"kind":"session.begin"' in msg      # clipped tail rides

    def test_drift_raises_even_without_stats(self):
        # codex runs --json regardless of stats: stdout is never the
        # answer, so the guard must hold in plain mode too
        agent = Ranger(model="m", backend="codex", cwd=".", memory=False,
                       stats=False)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.DRIFT)):
            with pytest.raises(RangerHarnessError, match="schema drift"):
                agent.ask("hello")

    def test_noisy_but_recognized_output_is_never_fatal(self):
        agent = Ranger(model="m", backend="codex", cwd=".", memory=False)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.NOISY)):
            assert agent.ask("hello") == "noisy but answered"

    def test_valid_events_stay_byte_identical(self):
        agent = Ranger(model="m", backend="codex", cwd=".", memory=False,
                       stats=True)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.VALID)):
            assert agent.ask("hello") == "all fine"
        assert agent.last["session"] == "th_9"
        assert agent.last["input_tokens"] == 1

    def test_empty_stdout_success_stays_legal(self):
        agent = Ranger(model="m", backend="codex", cwd=".", memory=False)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("")):
            assert agent.ask("hello") == ""

    def test_nonzero_exit_keeps_its_own_error_shape(self):
        agent = Ranger(model="m", backend="codex", cwd=".", memory=False,
                       retries=0)
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run(self.DRIFT, stderr="boom",
                                              returncode=3)):
            with pytest.raises(RangerHarnessError,
                               match=r"run failed \(exit 3\)"):
                agent.ask("hello")

    def test_drift_retries_like_other_harness_failures_then_recovers(self):
        agent = Ranger(model="m", backend="codex", cwd=".", memory=False,
                       retries=1)
        outcomes = [fake_run(self.DRIFT), fake_run(self.VALID)]
        with mock.patch("ranger._engine._Popen", side_effect=outcomes):
            assert agent.ask("hello") == "all fine"

    def test_drift_exhausting_retries_still_raises(self):
        agent = Ranger(model="m", backend="codex", cwd=".", memory=False,
                       retries=1)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run(self.DRIFT)] * 2) as spawn:
            with pytest.raises(RangerHarnessError, match="no parseable"):
                agent.ask("hello")
        assert spawn.call_count == 2          # 1 attempt + 1 retry


class TestRetries:
    def test_retries_survives_failing_then_succeeding_transport(self):
        agent = Ranger(cwd=".", retries=2)
        outcomes = [
            fake_run("", stderr="boom", returncode=1),
            fake_run("all good"),
        ]
        with mock.patch("ranger._engine._Popen", side_effect=outcomes):
            assert agent.ask("hello") == "all good"
        # exactly two transport attempts: one failure, one success
        assert len(outcomes) == 2

    def test_retries_zero_raises_immediately(self):
        agent = Ranger(cwd=".", retries=0)
        with mock.patch(
            "ranger._engine._Popen", return_value=fake_run("", stderr="x", returncode=1)
        ) as run_mock:
            with pytest.raises(RangerHarnessError):
                agent.ask("hello")
        run_mock.assert_called_once()

    def test_retries_exhausted_raises(self):
        agent = Ranger(cwd=".", retries=2)
        with mock.patch(
            "ranger._engine._Popen",
            side_effect=[fake_run("", stderr="x", returncode=1)] * 3,
        ) as run_mock:
            with pytest.raises(RangerHarnessError):
                agent.ask("hello")
        # 1 initial attempt + 2 retries
        assert run_mock.call_count == 3

    def test_per_call_retry_override(self):
        agent = Ranger(cwd=".")
        outcomes = [
            fake_run("", stderr="x", returncode=1),
            fake_run("recovered"),
        ]
        with mock.patch("ranger._engine._Popen", side_effect=outcomes):
            assert agent.ask("hello", retries=1) == "recovered"

    def test_retry_on_timeout(self):
        agent = Ranger(cwd=".", timeout=5, retries=1)
        outcomes = [
            subprocess.TimeoutExpired(cmd="x", timeout=5),
            fake_run("made it"),
        ]
        with mock.patch("ranger._engine._Popen", side_effect=outcomes):
            assert agent.ask("hello") == "made it"

    def test_contract_failure_never_retries(self):
        agent = Ranger(cwd=".", retries=3)
        with mock.patch(
            "ranger._engine._Popen", return_value=fake_run("Probably fine?")
        ) as run_mock:
            with pytest.raises(RangerError) as exc_info:
                agent.check("all tests pass")
        # immediate raise — prompt-contract failures consume no retries
        run_mock.assert_called_once()
        assert not isinstance(exc_info.value, (RangerTimeout, RangerHarnessError))
        assert type(exc_info.value) is RangerError


class TestLogging:
    """Stdlib logging: DEBUG per run, INFO per loop iteration.

    ranger configures NO handlers and never writes log output to the
    pretty stderr spinner UI; records go to the 'ranger' logger only.
    """

    def test_module_logger_is_ranger(self):
        assert ranger._LOG is logging.getLogger("ranger")
        assert not logging.getLogger("ranger").handlers  # no handlers wired

    def test_one_debug_record_per_run(self, caplog):
        """One DEBUG record at run start and one at run finish, per command."""
        agent = Ranger(cwd=".")
        with caplog.at_level(logging.DEBUG, logger="ranger"):
            with mock.patch(
                "ranger._engine._Popen", return_value=fake_run("hello back")
            ):
                assert agent.ask("hi") == "hello back"
        debugs = [r.getMessage() for r in caplog.records
                  if r.name == "ranger" and r.levelno == logging.DEBUG]
        assert len(debugs) == 2, debugs
        assert sum(m.startswith("run start") for m in debugs) == 1
        assert sum(m.startswith("run finish") for m in debugs) == 1

    def test_debug_start_and_finish_records(self, caplog):
        """Run start/finish both carry model, command label and duration."""
        agent = Ranger(cwd=".")
        with caplog.at_level(logging.DEBUG, logger="ranger"):
            with mock.patch(
                "ranger._engine._Popen", return_value=fake_run("ok")
            ):
                agent.do("write a file")
        messages = [r.getMessage() for r in caplog.records
                    if r.name == "ranger"]
        starts = [m for m in messages if m.startswith("run start")]
        finishes = [m for m in messages if m.startswith("run finish")]
        assert len(starts) == 1 and len(finishes) == 1
        assert "label=do" in starts[0] and "model=" in starts[0]
        assert "label=do" in finishes[0] and "duration=" in finishes[0]

    def test_one_info_record_per_until_iteration(self, caplog):
        """Each until() iteration emits exactly one INFO record."""
        agent = Ranger(cwd=".")
        ok_flags = iter([False, False, True])   # pre-check, iter 1, iter 2

        def fake_gate(cmd, timeout=None):
            return next(ok_flags)

        with caplog.at_level(logging.INFO, logger="ranger"):
            outs = [fake_run("step: fix the parser test"),      # ask() iter 1
                    fake_run("fixed the parser"),               # do()  iter 1
                    fake_run("step: add a regression test"),     # ask() iter 2
                    fake_run("added the test")]                 # do()  iter 2
            with mock.patch("ranger._engine._Popen", side_effect=outs), \
                    mock.patch.object(Ranger, "gate",
                                      side_effect=fake_gate) as g:
                result = agent.until(
                    "make tests pass",
                    gate_cmd="python -m pytest -q",
                    max_iter=2,
                )
        assert result["achieved"] is True
        assert g.call_count == 3   # vacuous pre-check + two work gates
        infos = [r for r in caplog.records
                 if r.name == "ranger" and r.levelno == logging.INFO]
        assert len(infos) == 2, [r.getMessage() for r in infos]
        assert "iteration 1/2" in infos[0].getMessage()
        assert "iteration 2/2" in infos[1].getMessage()
        assert "gate(gate_cmd)" in infos[0].getMessage()
    def test_info_record_per_refine_with_iteration(self, caplog):
        """Each refine_with() round emits one INFO record with the verdict."""
        builder = Ranger(cwd=".")
        critic = Ranger(cwd=".")
        review_results = iter([
            {"passed": False, "verdict": "REJECT",
             "findings": "no test", "changes": "add a test"},
            {"passed": True, "verdict": "APPROVE",
             "findings": "test present", "changes": "none"},
        ])
        with caplog.at_level(logging.INFO, logger="ranger"):
            with mock.patch(
                "ranger._engine._Popen", return_value=fake_run("work done")
            ), mock.patch.object(
                Ranger, "review", side_effect=lambda *a, **k: next(review_results)
            ):
                outcome = builder.refine_with(critic, "add a test",
                                              max_iter=2)
        assert outcome["approved"] is True
        infos = [r for r in caplog.records
                 if r.name == "ranger" and r.levelno == logging.INFO]
        assert len(infos) == 2, [r.getMessage() for r in infos]
        assert "refine_with iteration 1/2 · verdict=REJECT" == infos[0].getMessage()
        assert "refine_with iteration 2/2 · verdict=APPROVE" == infos[1].getMessage()

    def test_no_log_writes_to_spinner_ui(self):
        """Logging configures no handlers; the pretty UI path is untouched."""
        logger = logging.getLogger("ranger")
        assert logger.handlers == []



class TestEnv:
    """The per-instance env= setting merges over inherited os.environ for the
    child CLI process (extend, never replace). All subprocess calls mocked."""

    def test_env_overlay_extends_not_replaces_run(self):
        agent = Ranger(cwd=".", env={"RANGER_TEST_MARKER": "1"})
        with session_free_environ(), mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi")
            child_env = run_mock.call_args.kwargs["env"]
            # overlay key present ...
            assert child_env["RANGER_TEST_MARKER"] == "1"
            # ... and the inherited environment survived (extend, not
            # replace) — compared INSIDE the pinned environ
            inherited = dict(os.environ)
            assert child_env is not None
            assert child_env == {**inherited, "PWD": agent.cwd,
                                 "RANGER_TEST_MARKER": "1"}

    def test_env_overlay_overwrites_same_name_key(self):
        agent = Ranger(cwd=".", env={"PATH": "/custom/bin"})
        with mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.do("work")
        child_env = run_mock.call_args.kwargs["env"]
        assert child_env["PATH"] == "/custom/bin"   # overlay wins
        assert child_env != dict(os.environ)        # but the rest is intact

    def test_env_none_inherits_everything_as_today(self):
        agent = Ranger(cwd=".")
        # everything EXCEPT the always-stripped session-identity vars
        # (issue #60) — pinned session-free so the assertion is exact
        with session_free_environ(), mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi")
            assert run_mock.call_args.kwargs["env"] == {
                **os.environ, "PWD": agent.cwd}

    def test_env_none_without_cwd_is_full_inherit(self):
        agent = Ranger(env=None)
        with session_free_environ(), mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi")
        assert run_mock.call_args.kwargs["env"] is None

    def test_env_overlay_reaches_gate_process(self):
        agent = Ranger(cwd=".", env={"RANGER_TEST_MARKER": "1"})
        with session_free_environ(), \
                mock.patch("ranger.subprocess.Popen") as popen_mock:
            popen_mock.return_value.communicate.return_value = ("", "")
            popen_mock.return_value.returncode = 0
            agent.gate("true")
            child_env = popen_mock.call_args.kwargs["env"]
            assert child_env["RANGER_TEST_MARKER"] == "1"
            assert "PWD" in child_env
            assert child_env == {**os.environ, "PWD": agent.cwd,
                                 "RANGER_TEST_MARKER": "1"}

    def test_env_per_call_override_beats_instance_setting(self):
        agent = Ranger(cwd=".", env={"RANGER_TEST_MARKER": "instance"})
        with mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi", env={"RANGER_TEST_MARKER": "call"})
        child_env = run_mock.call_args.kwargs["env"]
        assert child_env["RANGER_TEST_MARKER"] == "call"

    def test_env_with_config_override(self):
        agent = Ranger(cwd=".")
        clone = agent.with_config(env={"RANGER_TEST_MARKER": "clone"})
        with mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            clone.ask("hi")
        child_env = run_mock.call_args.kwargs["env"]
        assert child_env["RANGER_TEST_MARKER"] == "clone"


class TestVacuousGateDetection:
    """until() must not claim an agent win over a gate that was green
    before any work — run 1 of the issue-#1 experiment false-greened
    exactly this way. Honesty rule: pre-check the gate, report
    already_green instead of a fake 1-iteration success.
    """

    def test_green_gate_cmd_never_runs_the_agent(self):
        """Gate green before iteration 1 -> zero agent work, already_green."""
        agent = Ranger(cwd=".")
        with mock.patch.object(Ranger, "gate", return_value=True) as g, \
                mock.patch("ranger._engine._Popen") as run_mock:
            out = agent.until("make tests pass",
                              gate_cmd="true", max_iter=3)
        assert out["achieved"] is True
        assert out["iterations"] == 0
        assert out["already_green"] is True
        assert out["steps"] == []
        g.assert_called_once()          # the pre-check, and nothing else
        run_mock.assert_not_called()    # no ask/do model runs happened

    def test_green_condition_precheck_reports_already_green(self):
        agent = Ranger(cwd=".")
        with mock.patch.object(Ranger, "check", return_value=True) as c, \
                mock.patch("ranger._engine._Popen") as run_mock:
            out = agent.until("goal already true",
                              condition="is it true?", max_iter=3)
        assert out["already_green"] is True and out["iterations"] == 0
        c.assert_called_once()
        run_mock.assert_not_called()

    def test_red_gate_precheck_proceeds_to_work_normally(self):
        """A red pre-check costs one gate run, then the loop proceeds."""
        agent = Ranger(cwd=".")
        gate_flags = iter([False, True])       # pre-check red, then green
        def fake_gate(cmd, timeout=None):
            return next(gate_flags)
        outs = [fake_run("step: fix it"),        # ask() iteration 1
                fake_run("fixed it")]            # do()  iteration 1
        with mock.patch.object(Ranger, "gate",
                               side_effect=fake_gate) as g, \
                mock.patch("ranger._engine._Popen", side_effect=outs):
            out = agent.until("make tests pass",
                              gate_cmd="pytest", max_iter=2)
        assert out["achieved"] is True and out["iterations"] == 1
        assert out.get("already_green") is not True
        assert g.call_count == 2               # pre-check + iteration 1

    def test_no_already_green_key_on_real_work(self):
        """Normal (non-vacuous) achievement keys stay backward compatible."""
        agent = Ranger(cwd=".")
        gate_flags = iter([False, True])
        def fake_gate(cmd, timeout=None):
            return next(gate_flags)
        outs = [fake_run("step"), fake_run("done")]
        with mock.patch.object(Ranger, "gate", side_effect=fake_gate), \
                mock.patch("ranger._engine._Popen", side_effect=outs):
            out = agent.until("goal", gate_cmd="x", max_iter=1)
        assert "already_green" not in out
        assert out["achieved"] is True and out["iterations"] == 1


class TestEnvLayering:
    """Per-call env must extend the instance env, not replace it.

    Run 2 of the issue-#1 experiment shipped a near-miss: a per-call
    env={"BAR": "2"} silently wiped the instance env={"FOO": "1"}.
    Correct contract: same-key wins per-call, unrelated keys survive.
    Spotted by a human-run spot-check, not by the agent's own tests.
    """

    def test_per_call_env_keeps_unrelated_instance_keys(self):
        agent = Ranger(cwd=".", env={"FOO": "1", "SHARED": "instance"})
        child = agent._child_env({"BAR": "2", "SHARED": "call"})
        assert child["FOO"] == "1"           # untouched instance key
        assert child["BAR"] == "2"           # added per call
        assert child["SHARED"] == "call"     # same key: per call wins

    def test_per_call_none_env_means_use_instance_not_clear(self):
        agent = Ranger(cwd=".", env={"FOO": "1"})
        assert agent._child_env()["FOO"] == "1"
        assert agent._child_env(None)["FOO"] == "1"  # None never clears


class TestEnvDeny:
    """issue #33: the env_deny rail — listed env NAMES never reach the
    spawned harness child. Applied AFTER the env= overlay, so an
    explicit overlay cannot smuggle a denied name back in (a rail an
    overlay can bypass is not a rail). Default None: byte-identical
    inheritance of today — modulo the always-on session-identity strip
    of issue #60 (see TestSessionIdentityStrip). All subprocess calls
    mocked."""

    def test_denied_name_is_stripped_from_the_child_env(self):
        agent = Ranger(cwd=".")
        agent.env_deny = ["RANGER_TEST_SECRET"]
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")) as run_mock:
            agent.ask("hi")
        assert "RANGER_TEST_SECRET" not in run_mock.call_args.kwargs["env"]

    def test_rail_strips_after_the_overlay_bypass_blocked(self):
        # pinned decision: an explicit env={"NAME": ...} carrying a
        # denied name is stripped TOO — the rail cannot be overridden
        agent = Ranger(cwd=".")
        agent.env_deny = ["AWS_SECRET_ACCESS_KEY"]
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")) as run_mock:
            agent.ask("hi", env={"AWS_SECRET_ACCESS_KEY": "leak",
                                 "KEPT": "1"})
        child_env = run_mock.call_args.kwargs["env"]
        assert "AWS_SECRET_ACCESS_KEY" not in child_env
        assert child_env["KEPT"] == "1"        # unrelated keys survive

    def test_per_call_deny_replaces_the_policy_like_allow_deny(self):
        agent = Ranger(cwd=".")
        agent.env_deny = ["ONE"]
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")) as run_mock:
            agent.ask("hi", env_deny=["TWO"], env={"ONE": "a", "TWO": "b"})
        child_env = run_mock.call_args.kwargs["env"]
        assert "ONE" in child_env and "TWO" not in child_env

    def test_with_config_keeps_a_deny_policy(self):
        clone = Ranger(cwd=".", env={"RANGER_TEST_MARKER": "1"}) \
            .with_config(env_deny=["RANGER_TEST_MARKER"])
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")) as run_mock:
            clone.ask("hi")
        assert "RANGER_TEST_MARKER" not in run_mock.call_args.kwargs["env"]

    def test_absent_names_are_silent_noops(self):
        agent = Ranger(cwd=".")
        agent.env_deny = ["NEVER_SET_ANYWAY"]
        with session_free_environ(), mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi")
            assert run_mock.call_args.kwargs["env"] == {
                **os.environ, "PWD": agent.cwd}

    def test_deny_without_overlay_builds_explicit_env_even_cwd_less(self):
        # cwd=None + no overlay normally means env=None (full inherit);
        # with a rail active the env must become explicit, or the denied
        # names would leak through Popen's inherit-everything default
        agent = Ranger()
        agent.env_deny = ["RANGER_TEST_SECRET"]
        with session_free_environ(), mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi")
            child_env = run_mock.call_args.kwargs["env"]
            assert child_env is not None
            assert "RANGER_TEST_SECRET" not in child_env
            assert child_env == dict(os.environ)

    def test_default_none_is_byte_identical_full_inherit(self):
        agent = Ranger()
        assert agent.env_deny is None
        with session_free_environ(), mock.patch(
            "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi")
        assert run_mock.call_args.kwargs["env"] is None

    def test_bad_specs_refuse_on_the_shared_seam_before_spawn(self):
        agent = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen") as spawn_mock:
            for bad in ("SECRET", 42, {"A": 1}, [42], [""]):
                with pytest.raises((TypeError, ValueError)):
                    agent.ask("hi", env_deny=bad)
                with pytest.raises((TypeError, ValueError)):
                    agent.quote("hi", env_deny=bad)  # seam validates too
            spawn_mock.assert_not_called()


class TestLeanEnv:
    """issue #61: the lean_env policy — a CURATED child environment.

    lean_env=True (per call, `with_config` policy, or attribute) builds
    the harness child's env from the FROZEN curated base
    (`_LEAN_ENV_KEYS` + the whole LC_* locale family) instead of
    os.environ — removing the inherited-config fleet multiplier
    wholesale: one inherited OPENCODE_*/MCP/plugin var boots ~10
    processes per one-shot child. Off by default: today's byte-identical
    full inheritance. All subprocess calls mocked; the parent env is
    PINNED so assertions are exact."""

    #: a fully pinned parent env: curated names + invasive noise
    ENV = {
        "PATH": "/usr/bin", "HOME": "/home/tester", "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8", "LC_CTYPE": "C.UTF-8", "LC_FOO": "fam",
        "TERM": "xterm-256color", "TMPDIR": "/place/vartmp",
        "SHELL": "/bin/bash", "USER": "tester", "LOGNAME": "tester",
        # noise the lean child must NOT see
        "OPENCODE_CONFIG": "/inherited.json",
        "OPENCODE_MCP_SERVERS": "mcp-everything",
        "OPENCODE_PLUGIN_IDS": "plugin-fleet",
        "AWS_SECRET_ACCESS_KEY": "shh",
        "RANGER_TEST_MARKER": "inherited",
    }

    def _pinned(self, extra=None):
        env = dict(self.ENV, **(extra or {}))
        return mock.patch.dict(os.environ, env, clear=True)

    def _curated(self, extra=None):
        """The expected curated base for ENV (+any pinned extras)."""
        from ranger._util import _LEAN_ENV_KEYS, _LEAN_ENV_PREFIXES
        pinned = dict(self.ENV, **(extra or {}))
        return {k: pinned[k] for k in _LEAN_ENV_KEYS if k in pinned} | {
            k: v for k, v in pinned.items()
            if k.startswith(_LEAN_ENV_PREFIXES)}

    def test_off_by_default_byte_identical_full_inherit(self):
        # lean_env defaults False and _child_env keeps today's exact
        # dict: invasive inherited vars present, nothing curated-only
        agent = Ranger()
        assert agent.lean_env is False
        agent = Ranger(cwd=".")
        with self._pinned():
            assert agent._child_env() == {**os.environ, "PWD": agent.cwd}
            assert agent._child_env({"EXTRA": "1"}) == {
                **os.environ, "PWD": agent.cwd, "EXTRA": "1"}

    def test_lean_child_is_curated_union_overlays(self):
        # environment INHERITANCE is bypassed: exactly curated ∪
        # overlays (PWD included when cwd is pinned) — nothing else
        agent = Ranger(cwd=".")
        with self._pinned(), mock.patch(
                "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi", lean_env=True)
        assert run_mock.call_args.kwargs["env"] == \
            self._curated() | {"PWD": agent.cwd}

    def test_lean_strips_invasive_inherited_vars(self):
        # one inherited OPENCODE_* / MCP / plugin var boots a fleet —
        # the wholesale fix: none of them reach the lean child
        agent = Ranger(cwd=".")
        with self._pinned(), mock.patch(
                "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi", lean_env=True)
        child_env = run_mock.call_args.kwargs["env"]
        for invasive in ("OPENCODE_CONFIG", "OPENCODE_MCP_SERVERS",
                         "OPENCODE_PLUGIN_IDS", "AWS_SECRET_ACCESS_KEY",
                         "RANGER_TEST_MARKER"):
            assert invasive not in child_env

    def test_lean_lc_family_and_lang_all_survive(self):
        # pinned family semantics: the WHOLE LC_* family passes
        # (LC_ALL, LC_CTYPE, even an exotic LC_FOO) alongside LANG
        agent = Ranger(cwd=".")
        with self._pinned(), mock.patch(
                "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi", lean_env=True)
            child = run_mock.call_args.kwargs["env"]
        assert (child["LANG"], child["LC_ALL"]) == \
            ("en_US.UTF-8", "en_US.UTF-8")
        assert child["LC_CTYPE"] == "C.UTF-8"
        assert child["LC_FOO"] == "fam"     # family, not exact names

    def test_lean_strip_session_id_beats_the_overlay(self):
        # strip is last-of-all even in lean mode (issue #60 composes):
        # inherited AND smuggled OPENCODE_SESSION_ID both lose
        agent = Ranger(cwd=".")
        with self._pinned(
                {"OPENCODE_SESSION_ID": "orchestrator-sess"}), mock.patch(
                "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi", lean_env=True,
                      env={"OPENCODE_SESSION_ID": "_attack", "KEPT": "1"})
        child_env = run_mock.call_args.kwargs["env"]
        assert "OPENCODE_SESSION_ID" not in child_env
        assert child_env["KEPT"] == "1"          # unrelated keys survive

    def test_lean_env_deny_strips_last(self):
        # the env_deny rail composes with lean: a denied curated name
        # is gone, and an overlay cannot smuggle it back
        agent = Ranger(cwd=".")
        with self._pinned(), mock.patch(
                "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi", lean_env=True, env_deny=["LANG", "LC_ALL"],
                      env={"LANG": "smuggled"})
        child_env = run_mock.call_args.kwargs["env"]
        assert "LANG" not in child_env
        assert "LC_ALL" not in child_env

    def test_lean_overlay_merges_over_the_curated_base(self):
        # same-key wins for the overlay — the curated base is a BASE,
        # and per-call env extends the instance env exactly as today
        agent = Ranger(cwd=".", env={"RANGER_TEST_MARKER": "instance",
                                     "PATH": "/instance/bin"})
        with self._pinned(), mock.patch(
                "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.ask("hi", lean_env=True,
                      env={"RANGER_TEST_MARKER": "call"})
        child_env = run_mock.call_args.kwargs["env"]
        assert child_env["PATH"] == "/instance/bin"   # instance overlay
        assert child_env["RANGER_TEST_MARKER"] == "call"  # per-call wins

    def test_lean_explicit_config_overlay_survives_inheritance_dies(self):
        # THE lean-child recipe's contract: env={"OPENCODE_CONFIG": ...}
        # is an explicit opt-in and SURVIVES, while the same var
        # merely INHERITED from the parent is gone — tribal knowledge
        # (issue #60's per-caller recipe) made wholesale
        LEAN_CFG = "/explicit/lean-opencode.json"
        agent = Ranger(cwd=".").with_config(
            lean_env=True, env={"OPENCODE_CONFIG": LEAN_CFG})
        with self._pinned({"OPENCODE_MCP_SERVERS": "mcp-everything"}), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as run_mock:
            agent.ask("hi")
        child_env = run_mock.call_args.kwargs["env"]
        assert child_env["OPENCODE_CONFIG"] == LEAN_CFG    # opted in
        assert "OPENCODE_MCP_SERVERS" not in child_env    # inherited → gone

    def test_lean_cwd_pwd_logic_and_cwd_less_absence(self):
        # PWD rides the lean base exactly like full inherit mode —
        # pinned when cwd is set, absent when cwd is None; and a
        # FALSY lean is today's full-inherit dict, byte for byte
        with self._pinned():
            agent = Ranger(cwd="/tmp")
            assert agent._child_env(lean=True)["PWD"] == "/tmp"
            assert agent._child_env(lean=False) == {**os.environ,
                                                    "PWD": "/tmp"}
            bare = Ranger()
            child = bare._child_env(lean=True)
            assert "PWD" not in child
            assert child == self._curated()

    def test_lean_policy_via_with_config_and_per_call_override(self):
        # policy + per-call precedence: with_config keeps it, the
        # per-call value beats the policy ( falsehood opts back out)
        agent = Ranger(cwd=".")
        with self._pinned(), mock.patch(
                "ranger._engine._Popen", return_value=fake_run("ok")
        ) as run_mock:
            agent.with_config(lean_env=True).ask("hi")
            assert ("RANGER_TEST_MARKER"
                    not in run_mock.call_args.kwargs["env"])
            agent.with_config(lean_env=True).ask("hi", lean_env=False)
            assert (run_mock.call_args.kwargs["env"]
                    ["RANGER_TEST_MARKER"] == "inherited")

    def test_lean_failure_is_todays_honest_harness_error(self):
        # a lean child missing a needed var fails EXACTLY like today —
        # RangerHarnessError with the CLI's own stderr; no guessing,
        # no var added behind the caller's back, no full-inherit fallback
        agent = Ranger(cwd=".").with_config(lean_env=True)
        with self._pinned(), mock.patch(
                "ranger._engine._Popen",
                return_value=fake_run("", stderr="NEEDED_VAR is not set",
                                      returncode=1)):
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hi")
        assert "NEEDED_VAR is not set" in str(info.value)
        assert info.value.capacity is False

    def test_lean_scopes_gate_and_git_to_todays_env(self):
        # scope mirrors env_deny: gate() (and git plumbing) keep the
        # full-inherit env even with a lean policy on the agent
        agent = Ranger(cwd=".").with_config(lean_env=True)
        with self._pinned(), \
                mock.patch("ranger.subprocess.Popen") as popen_mock:
            popen_mock.return_value.communicate.return_value = ("", "")
            popen_mock.return_value.returncode = 0
            agent.gate("true")
            assert popen_mock.call_args.kwargs["env"]["RANGER_TEST_MARKER"] \
                == "inherited"

    def test_lean_bad_value_refuses_at_the_shared_seam(self):
        # the bool-policy validation shape (like evidence): non-bool
        # values refuse EARLY at the seam — per-call AND quote() — and
        # no spawn ever happens
        agent = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen") as spawn_mock:
            for bad in ("yes", "truthy-string", 1, 0, [True]):
                with pytest.raises(ValueError, match="lean_env"):
                    agent.ask("hi", lean_env=bad)
                with pytest.raises(ValueError, match="lean_env"):
                    agent.quote("hi", lean_env=bad)  # seam validates too
            spawn_mock.assert_not_called()
        # None (like evidence) and plain bools are accepted spellings
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")) as ok_mock:
            agent.ask("hi", lean_env=None)      # None = off, like evidence
            agent.ask("hi", lean_env=False)
            assert ok_mock.call_count == 2

    def test_lean_frozen_allowlist_is_named_and_minimal(self):
        # the curated set is policy: it stays frozen and defended —
        # widening needs a demonstrated harness need, never a guess
        from ranger._util import _LEAN_ENV_KEYS, _LEAN_ENV_PREFIXES
        assert _LEAN_ENV_KEYS == ("PATH", "HOME", "LANG", "TERM", "TMPDIR",
                                  "SHELL", "USER", "LOGNAME")
        assert _LEAN_ENV_PREFIXES == ("LC_",)
        # and nothing OPENCODE_*/MCP-ish is anywhere in the family
        assert not any(k.startswith("OPENCODE_") for k in _LEAN_ENV_KEYS)

    def test_session_free_environ_helper_unaffected_by_lean(self):
        # the #60 test helper stays a session-only pin: composed with
        # a lean run the child sees the curated base of the pinned
        # env — and no session identity either way
        agent = Ranger()
        with session_free_environ():
            with self._pinned():
                child = agent._child_env(lean=True)
            assert "OPENCODE_SESSION_ID" not in child
            assert child == self._curated()
    """issue #60: the harness's own session-identity vars
    (SESSION_ENV_STRIP = OPENCODE_SESSION_ID today) NEVER reach the
    spawned child — inherited or smuggled via an explicit env= overlay.
    Without the strip, a child harness recursively ATTACHES to the
    orchestrator's session, and runner N's context silently colors
    runner M's runs. Always on, no opt-out: the supported channel for
    forwarding a session is the explicit session= run option. The rest
    of os.environ still passes through byte-identically."""

    def test_session_id_is_stripped_from_the_child_by_default(self):
        agent = Ranger(cwd=".")
        with mock.patch.dict(os.environ,
                             {"OPENCODE_SESSION_ID": "orchestrator-sess"}), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as run_mock:
            agent.ask("hi")
        child_env = run_mock.call_args.kwargs["env"]
        assert child_env is not None          # had to become explicit
        assert "OPENCODE_SESSION_ID" not in child_env

    def test_all_other_inherited_vars_stay_byte_identical(self):
        agent = Ranger(cwd=".")
        with mock.patch.dict(os.environ,
                             {"OPENCODE_SESSION_ID": "orchestrator-sess",
                              "RANGER_TEST_MARKER": "kept"}), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as run_mock:
            agent.ask("hi")
            child_env = run_mock.call_args.kwargs["env"]
            # every NON-session-identity var survived untouched —
            # compared INSIDE the pinned environ
            assert child_env == {k: v for k, v in
                                 {**os.environ, "PWD": agent.cwd}.items()
                                 if k != "OPENCODE_SESSION_ID"}

    def test_explicit_overlay_cannot_smuggle_the_session_back(self):
        # pinned decision: the default strip applies AFTER the overlay,
        # exactly like env_deny — a rail an overlay can bypass is not
        # a rail, and there is no opt-out (issue #60 defense)
        agent = Ranger(cwd=".")
        with mock.patch.dict(os.environ,
                             {"OPENCODE_SESSION_ID": "orchestrator-sess"}), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as run_mock:
            agent.ask("hi", env={"OPENCODE_SESSION_ID": "_attack",
                                 "KEPT": "1"})
        child_env = run_mock.call_args.kwargs["env"]
        assert "OPENCODE_SESSION_ID" not in child_env
        assert child_env["KEPT"] == "1"       # unrelated keys survive

    def test_session_strip_composes_with_env_deny(self):
        agent = Ranger().with_config(env_deny=["RANGER_TEST_SECRET"])
        with mock.patch.dict(os.environ,
                             {"OPENCODE_SESSION_ID": "orchestrator-sess",
                              "RANGER_TEST_SECRET": "shh"}), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as run_mock:
            agent.ask("hi")
        child_env = run_mock.call_args.kwargs["env"]
        assert "RANGER_TEST_SECRET" not in child_env
        assert "OPENCODE_SESSION_ID" not in child_env  # both rails hold

    def test_gate_and_cwd_less_none_fast_path_untouched(self):
        # WITHOUT a session var in the parent env, the None fast path
        # (byte-identical full inherit, zero copies) still exists
        agent = Ranger()
        with session_free_environ(), mock.patch("ranger._engine._Popen",
                                                 return_value=fake_run("ok")) \
                as run_mock:
            agent.ask("hi")
        assert run_mock.call_args.kwargs["env"] is None

    def test_strip_list_is_minimal_and_named(self):
        # the default deny-list is policy: adding a name needs a
        # demonstrated harness-identity binding, never a guess
        from ranger._util import SESSION_ENV_STRIP
        assert SESSION_ENV_STRIP == ("OPENCODE_SESSION_ID",)


class TestCapacityCrash:
    """issue #60: exit -6 (SIGABRT — a Bun/JSC failed-allocation abort
    under a memcg limit) and stderr thread/resource-exhaustion
    signatures ("Failed to start HTTP Client thread", "EAGAIN") are
    ENVIRONMENT pressure, not prompt/model failure. One shape at the
    shared seam (law 5): RangerHarnessError.capacity flags them — no
    subclass — and the retry loops pace capacity retries with the
    fixed escalating backoff (2.0 / 8.0 / 30.0 s). Mocked sleeps, no
    wall-clock sensitivity."""

    def _die(self, stderr: str, returncode: int = -6):
        return fake_run("", stderr=stderr, returncode=returncode)

    def test_sigabrt_exit_is_classified_capacity(self):
        agent = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen",
                        return_value=self._die("")):
            with pytest.raises(RangerHarnessError, match="exit -6") as info:
                agent.ask("hello")
        assert info.value.capacity is True

    def test_eagain_thread_stderr_is_classified_capacity(self):
        agent = Ranger(cwd=".")
        with mock.patch(
            "ranger._engine._Popen",
            return_value=self._die(
                "Failed to start HTTP Client thread: EAGAIN",
                returncode=1),
        ):
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        assert info.value.capacity is True

    def test_ordinary_nonzero_exit_is_not_classified(self):
        agent = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("", stderr="boom",
                                               returncode=3)):
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        assert info.value.capacity is False

    def test_class_default_is_not_capacity(self):
        # a bare RangerHarnessError (e.g. missing CLI) is never capacity
        assert RangerHarnessError("x").capacity is False

    def test_timeout_is_not_classified_capacity(self):
        agent = Ranger(cwd=".", timeout=5)
        with mock.patch(
            "ranger._engine._Popen",
            side_effect=subprocess.TimeoutExpired(cmd="x", timeout=5),
        ):
            with pytest.raises(RangerTimeout) as info:
                agent.ask("hello")
        assert getattr(info.value, "capacity", False) is False

    def test_capacity_retries_sleep_the_escalating_schedule(self):
        agent = Ranger(cwd=".", retries=3)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[self._die("")] * 4), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        # 1 initial attempt + 3 retries, paced 2.0 → 8.0 → 30.0
        assert sleep_mock.call_args_list == [
            mock.call(2.0), mock.call(8.0), mock.call(30.0)]
        assert info.value.capacity is True       # final error unchanged

    def test_capacity_backoff_caps_at_the_last_milestone(self):
        agent = Ranger(cwd=".", retries=5)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[self._die("")] * 6), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerHarnessError):
                agent.ask("hello")
        assert sleep_mock.call_args_list == [
            mock.call(2.0), mock.call(8.0),
            mock.call(30.0), mock.call(30.0), mock.call(30.0)]

    def test_non_capacity_failure_respawns_instantly(self):
        agent = Ranger(cwd=".", retries=2)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run("", stderr="x",
                                               returncode=1)] * 3), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        sleep_mock.assert_not_called()           # today's instant respawn
        assert info.value.capacity is False

    def test_capacity_crash_recovers_after_the_pace(self):
        agent = Ranger(cwd=".", retries=2)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[self._die(""), fake_run("recovered")]), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            assert agent.ask("hello") == "recovered"
        assert sleep_mock.call_args_list == [mock.call(2.0)]

    def test_exhausted_capacity_retries_raise_the_same_honest_error(self):
        # law 3: backoff paces, it never swallows exhaustion — the
        # final failure keeps today's class AND message
        agent = Ranger(cwd=".", retries=1)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[self._die("")] * 2), \
                mock.patch("ranger._engine.time.sleep"):
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        assert type(info.value) is RangerHarnessError
        assert str(info.value) == "opencode run failed (exit -6):\n"


class TestChildLimits:
    """issue #62: per-child resource rails — optional prlimit caps.

    `child_limits={"as_mb": ..., "cpu_s": ..., "nproc": ...,
    "nofile": ...}` (per call, `with_config` policy, or attribute)
    arms the harness child with its OWN rlimits via a `prlimit(1)`
    argv wrapper resolved at the shared prep seam, so one runaway
    dies at ITS limit instead of eating the fleet's shared budget.
    Off by default: argv and spawn kwargs are byte-identical today.
    A capped child's kill signatures (SIGKILL -9 / SIGXCPU -24 under
    the policy, SIGABRT/EAGAIN as always) classify capacity, so cap
    deaths pace backoff instead of laundering as model failures. All
    spawns mocked; the PATH probe for prlimit is stubbed (no real
    rlimit is ever set in tests)."""

    #: one full policy → its deterministic alphabetical-key prefix
    CAPS = {"as_mb": 1024, "cpu_s": 600, "nofile": 256, "nproc": 64}
    PREFIX = ["prlimit", "--as=1073741824", "--cpu=600",
              "--nofile=256", "--nproc=64"]
    WHICH = "ranger._engine.shutil.which"
    ASYNC_SPAWN = "asyncio.create_subprocess_exec"

    def _which_ok(self):
        return mock.patch(self.WHICH, return_value="/usr/sbin/prlimit")

    class _FakeAsyncProc:
        returncode = 0

        async def communicate(self):
            return b"ok\n", b""

    def _async_factory(self, calls, returncode=0):
        async def factory(*cmd, **kw):
            calls.append({"argv": list(cmd), "kwargs": kw})
            proc = self._FakeAsyncProc()
            proc.returncode = returncode
            return proc
        return factory

    def test_off_by_default_spawn_argv_and_kwargs_byte_identical(self):
        agency = Ranger(cwd=".")
        assert agency.child_limits is None
        with mock.patch(
                "ranger._engine._Popen",
                return_value=fake_run("ok")) as run_mock, \
                mock.patch(self.WHICH) as which_mock:
            agency.ask("hi")
        argv, kwargs = run_mock.call_args.args, run_mock.call_args.kwargs
        assert argv[0][0] == "opencode"        # the bare backend argv
        assert "prlimit" not in argv[0]
        assert "preexec_fn" not in kwargs      # no Python-side fork hook
        which_mock.assert_not_called()         # no PATH probe either

    def test_policy_prefixes_the_sync_spawn_argv(self):
        agency = Ranger(cwd=".")
        with mock.patch(
                "ranger._engine._Popen",
                return_value=fake_run("ok")) as run_mock, \
                self._which_ok() as which_mock:
            agency.ask("hi", child_limits=self.CAPS)
        argv = run_mock.call_args.args[0]
        assert argv == self.PREFIX + argv[len(self.PREFIX):]
        assert argv[:5] == self.PREFIX
        assert argv[5] == "opencode"           # the real CLI follows
        which_mock.assert_called_once_with("prlimit")

    def test_async_twin_gets_the_same_prefixed_argv(self):
        agency = Ranger(cwd=".")
        calls = []
        with mock.patch(self.ASYNC_SPAWN,
                        side_effect=self._async_factory(calls)), \
                self._which_ok():
            asyncio.run(agency.ask_async("hi", child_limits=self.CAPS))
        argv = calls[0]["argv"]
        assert argv[:5] == self.PREFIX
        assert argv[5] == "opencode"           # sync and async: one seam

    def test_with_config_policy_and_per_call_precedence(self):
        # with_config keeps a policy; a per-call dict fully replaces it
        # (whole-value replace, like env=); per-call None CLEARS it
        agency = Ranger(cwd=".")
        policy = agency.with_config(child_limits={"as_mb": 512})
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")) as run_mock, \
                self._which_ok():
            policy.ask("hi")
        assert run_mock.call_args.args[0][:2] == ["prlimit", "--as=536870912"]
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")) as run_mock, \
                self._which_ok():
            policy.ask("hi", child_limits={"nproc": 8})
        assert run_mock.call_args.args[0][:2] == ["prlimit", "--nproc=8"]
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")) as run_mock:
            policy.ask("hi", child_limits=None)   # None = off for this call
        assert "prlimit" not in run_mock.call_args.args[0]

    def test_bad_specs_refuse_at_the_seam_before_spawn(self):
        agency = Ranger(cwd=".")
        bad_specs = ["yes", 1024, [("as_mb", 2)], {},        # non-dict/empty
                     {"rlimit_as": 1},                        # unknown key
                     {"as_mb": 0}, {"nproc": -1},             # not positive
                     {"nofile": True}, {"cpu_s": "600"},      # not ints
                     {"as_mb": 1.5}]
        with mock.patch("ranger._engine._Popen") as spawn_mock:
            for bad in bad_specs:
                with pytest.raises(ValueError, match="child_limits"):
                    agency.ask("hi", child_limits=bad)
                with pytest.raises(ValueError, match="child_limits"):
                    agency.quote("hi", child_limits=bad)  # seam validates too
            spawn_mock.assert_not_called()      # refused BEFORE any spawn

    def test_missing_prlimit_refuses_before_spawn(self):
        agency = Ranger(cwd=".")
        with mock.patch(self.WHICH, return_value=None), \
                mock.patch("ranger._engine._Popen") as spawn_mock:
            with pytest.raises(RangerError, match="prlimit"):
                agency.ask("hi", child_limits={"as_mb": 1024})
        spawn_mock.assert_not_called()      # never at child-run time

    def test_sigxcpu_death_under_a_cap_is_capacity(self):
        agency = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("", returncode=-24)), \
                self._which_ok():
            with pytest.raises(RangerHarnessError) as info:
                agency.ask("hi", child_limits={"cpu_s": 600})
        assert info.value.capacity is True

    def test_sigkill_death_under_a_cap_is_capacity(self):
        agency = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("", returncode=-9)), \
                self._which_ok():
            with pytest.raises(RangerHarnessError) as info:
                agency.ask("hi", child_limits={"as_mb": 256})
        assert info.value.capacity is True

    def test_sigkill_without_a_cap_keeps_todays_shape(self):
        # pinned: -9 is NOT unconditionally capacity — without the
        # policy it is more often a kernel OOM-kill / operator kill
        agency = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("", returncode=-9)):
            with pytest.raises(RangerHarnessError) as info:
                agency.ask("hi")
        assert info.value.capacity is False

    def test_ordinary_failure_under_a_cap_is_not_laundered(self):
        agency = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("", stderr="boom",
                                               returncode=3)), \
                self._which_ok():
            with pytest.raises(RangerHarnessError) as info:
                agency.ask("hi", child_limits=self.CAPS)
        assert info.value.capacity is False

    def test_nproc_fork_refusal_maps_through_the_eagain_marker(self):
        # an RLIMIT_NPROC hit surfaces as a fork EAGAIN on stderr —
        # classified capacity by the EXISTING #60 marker, capped or not
        agency = Ranger(cwd=".")
        with mock.patch(
                "ranger._engine._Popen",
                return_value=fake_run("", stderr="fork: retry: "
                                                "Resource temporarily "
                                                "unavailable: EAGAIN",
                                       returncode=1)), \
                self._which_ok():
            with pytest.raises(RangerHarnessError) as info:
                agency.ask("hi", child_limits={"nproc": 8})
        assert info.value.capacity is True

    def test_cap_death_paces_the_capacity_backoff(self):
        # the cap death flows into the SAME #60 escalation: retry 1
        # waits 2.0s before respawning into the same wall
        agency = Ranger(cwd=".", retries=1)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run("", returncode=-9)] * 2), \
                self._which_ok(), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerHarnessError) as info:
                agency.ask("hi", child_limits={"as_mb": 256})
        assert sleep_mock.call_args_list == [mock.call(2.0)]
        assert info.value.capacity is True

    def test_async_cap_death_classifies_capacity_too(self):
        agency = Ranger(cwd=".")
        calls = []
        with mock.patch(
                self.ASYNC_SPAWN,
                side_effect=self._async_factory(calls, returncode=-9)), \
                self._which_ok():
            with pytest.raises(RangerHarnessError) as info:
                asyncio.run(agency.ask_async("hi",
                                             child_limits={"as_mb": 256}))
        assert info.value.capacity is True



class TestCapacityCheck:
    """issue #63: pre-spawn cgroup capacity sensing — the `capacity_check`
    dict policy (`{"memory_pct": 90.0, "pids_pct": 90.0}`, per call,
    `with_config`, or attribute; no ctor keyword) reads the process's
    OWN cgroup v2 usage/limit at the shared prep seam — BEFORE any
    spawn, on BOTH transports — and refuses with `RangerCapacityError`
    (a distinct pre-spawn failure, never `RangerHarnessError.capacity`,
    never retried) instead of launching doomed children. Off by
    default: zero sensing reads, byte-identical runs. Honest negatives
    (v1 layout, missing files, "max" = no limit) are documented no-ops
    that PROCEED — never a fabricated verdict. All sensing goes
    through tmp_path cgroup fixtures pointed at the module seams; no
    real cgroup is touched, wall clocks never tick."""

    PROC = "ranger._capacity._PROC_SELF_CGROUP"
    MOUNTS = "ranger._capacity._PROC_MOUNTS"
    MOUNT = "ranger._capacity._CGROUP2_MOUNT"
    READ = "ranger._capacity._read_cgroup_file"
    ASYNC_SPAWN = "asyncio.create_subprocess_exec"
    #: near-limit: 972.8 MB of 1024 MB = 95.0% > every 90% threshold
    NEAR_MEMORY = ("972800000", "1024000000")
    HEALTHY_MEMORY = ("512000000", "1024000000")
    NEAR_PIDS = ("500", "512")            # 97.7% of 512
    HEALTHY_PIDS = ("10", "512")

    @staticmethod
    def _build_tree(tmp_path, *, entry="0::/", memory=None, pids=None,
                    proc_lines=None):
        """Write a mock cgroup v2 tree + /proc/self/cgroup under tmp_path."""
        root = tmp_path / "cgroup2"
        root.mkdir(exist_ok=True)
        proc = tmp_path / "self_cgroup"
        lines = None
        if entry is not None:                       # None → file absent
            lines = proc_lines if proc_lines is not None else [entry]
            proc.write_text("\n".join(lines) + "\n")
        v2 = [ln for ln in (lines or []) if ln.startswith("0::")]
        if v2:                                     # populate the v2 node
            rel = v2[0].split("::", 1)[1] or "/"
            base = root if rel == "/" else root / rel.lstrip("/")
            base.mkdir(parents=True, exist_ok=True)
            for name, pair in (("memory", memory), ("pids", pids)):
                if pair:
                    (base / f"{name}.current").write_text(pair[0])
                    (base / f"{name}.max").write_text(pair[1])
        return root, proc

    @classmethod
    def _cgroup(cls, tmp_path, *, via_mounts=True, **kw):
        """Patch the sensing seams at a tmp_path cgroup (context manager).

        ``via_mounts=True`` points the resolver at the tree through a
        mock /proc/mounts (the honest hybrid-host lookup — the
        standard-mount constant stays the real host path); False makes
        /proc/mounts unreadable and drives the constant fallback.
        """
        root, proc = cls._build_tree(tmp_path, **kw)
        stack = ExitStack()
        stack.enter_context(mock.patch(cls.PROC, str(proc)))
        if via_mounts:
            mounts = tmp_path / "proc_mounts"
            mounts.write_text(f"tmpfs {root} cgroup2 rw,nosuid 0 0\n")
            stack.enter_context(mock.patch(cls.MOUNTS, str(mounts)))
        else:
            stack.enter_context(
                mock.patch(cls.MOUNTS, str(tmp_path / "absent")))
            stack.enter_context(mock.patch(cls.MOUNT, str(root)))
        return stack

    def test_hybrid_unified_mount_resolved_from_proc_mounts(self, tmp_path):
        # Ubuntu-era hybrid hosts bind memory/pids to v1 and mount v2
        # at .../unified: /proc/mounts must name the tree, and the
        # refusal proves the lookup used it (the standard-mount
        # constant is NOT patched in this test)
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path, entry="0::/user.slice/session.scope",
                          memory=self.NEAR_MEMORY), \
                mock.patch("ranger._engine._Popen") as spawn_mock:
            with pytest.raises(RangerCapacityError) as info:
                agency.ask("hi", capacity_check={"memory_pct": 90.0})
        assert "95.0%" in str(info.value)
        spawn_mock.assert_not_called()

    def test_unreadable_proc_mounts_fall_back_to_standard_mount(
            self, tmp_path):
        # /proc/mounts hidden: sensing resolves the standard-mount
        # constant instead — no resolution failure ever fails a run
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path, via_mounts=False,
                          memory=self.NEAR_MEMORY), \
                mock.patch("ranger._engine._Popen") as spawn_mock:
            with pytest.raises(RangerCapacityError):
                agency.ask("hi", capacity_check={"memory_pct": 90.0})
        spawn_mock.assert_not_called()

    def test_off_by_default_no_sensing_reads(self):
        # None (default) = byte-identical today: the ONE file-read seam
        # never fires — pinned with a probe mock receiving ZERO calls
        agency = Ranger(cwd=".")
        assert agency.capacity_check is None
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("ok")), \
                mock.patch(self.READ) as read_mock:
            agency.ask("hi")
        read_mock.assert_not_called()

    def test_near_limit_memory_refuses_before_spawn_with_measured_numbers(
            self, tmp_path):
        agency = Ranger(cwd=".", retries=3)   # retries must never engage
        with self._cgroup(tmp_path, memory=self.NEAR_MEMORY), \
                mock.patch("ranger._engine._Popen") as spawn_mock, \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerCapacityError) as info:
                agency.ask("hi", capacity_check={"memory_pct": 90.0})
        msg = str(info.value)
        assert "95.0%" in msg                    # the MEASURED percentage
        assert "972800000" in msg and "1024000000" in msg   # and numbers
        assert "RSS" in msg                       # the sizing suggestion
        spawn_mock.assert_not_called()      # refused BEFORE any spawn
        sleep_mock.assert_not_called()     # attempts stayed 0: no retry

    def test_refusal_is_distinct_from_post_run_capacity(self, tmp_path):
        # law 3: NOT RangerHarnessError (post-run classification), no
        # .capacity attribute, never fed into the retry/backoff engine
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path, memory=self.NEAR_MEMORY), \
                mock.patch("ranger._engine._Popen") as spawn_mock:
            with pytest.raises(RangerCapacityError) as info:
                agency.ask("hi", capacity_check={"memory_pct": 1.0})
        assert not isinstance(info.value, RangerHarnessError)
        assert getattr(info.value, "capacity", False) is False
        spawn_mock.assert_not_called()

    def test_healthy_cgroup_proceeds_byte_identical(self, tmp_path):
        agency = Ranger(cwd=".", memory=False)
        spawns = []
        with self._cgroup(tmp_path, memory=self.HEALTHY_MEMORY,
                          pids=self.HEALTHY_PIDS), \
                mock.patch("ranger._engine._Popen",
                           side_effect=lambda *a, **k: (
                               spawns.append((list(a[0]), k)),
                               fake_run("ok"))[1]):
            agency.ask("hi")                   # no policy: today's spawn
            agency.ask("hi", capacity_check={"memory_pct": 90.0,
                                             "pids_pct": 90.0})
        assert len(spawns) == 2
        assert spawns[0] == spawns[1]          # argv AND kwargs: byte-equal

    def test_no_limit_memory_max_means_proceed(self, tmp_path):
        # "max" = NO limit configured: nothing to refuse against —
        # the documented no-op choice is PROCEED, never a fabricated
        # "capacity ok" nor a disguised refusal
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path, memory=("972800000", "max")), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as spawn_mock:
            assert agency.ask("hi", capacity_check={"memory_pct": 1.0})
        spawn_mock.assert_called_once()

    def test_v1_layout_is_documented_noop(self, tmp_path):
        # a cgroup v1 host lists named hierarchies, no 0:: entry —
        # ranger never guesses a verdict from the wrong layout
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path,
                          proc_lines=["12:memory:/user.slice",
                                      "3:pids:/user.slice"]), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as spawn_mock:
            assert agency.ask("hi", capacity_check={"memory_pct": 1.0})
        spawn_mock.assert_called_once()

    def test_missing_proc_self_cgroup_entry_is_documented_noop(
            self, tmp_path):
        # no /proc/self/cgroup at all (hidden container, non-Linux):
        # sensing failed and must never fail the run
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path, entry=None), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as spawn_mock:
            assert agency.ask("hi", capacity_check={"memory_pct": 1.0})
        spawn_mock.assert_called_once()

    def test_missing_resource_files_are_documented_noop(self, tmp_path):
        # the policy keys a resource whose files aren't readable —
        # no data, no verdict, no failure; the run proceeds
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path, memory=None, pids=None), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as spawn_mock:
            assert agency.ask("hi", capacity_check={"memory_pct": 90.0,
                                                    "pids_pct": 90.0})
        spawn_mock.assert_called_once()

    def test_pids_near_limit_refuses_symmetrically(self, tmp_path):
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path, memory=self.HEALTHY_MEMORY,
                          pids=self.NEAR_PIDS), \
                mock.patch("ranger._engine._Popen") as spawn_mock:
            with pytest.raises(RangerCapacityError) as info:
                agency.ask("hi", capacity_check={"pids_pct": 90.0})
        msg = str(info.value)
        assert "97.7%" in msg                    # 500/512, MEASURED
        assert "500" in msg and "512" in msg
        assert "pids" in msg
        spawn_mock.assert_not_called()

    def test_partial_policy_checks_only_listed_resources(self, tmp_path):
        # the memory wall is 95% but the policy names pids only —
        # sensing stays scoped to exactly the policy the caller wrote
        agency = Ranger(cwd=".")
        with self._cgroup(tmp_path, memory=self.NEAR_MEMORY,
                          pids=self.HEALTHY_PIDS), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")) as spawn_mock:
            agency.ask("hi", capacity_check={"pids_pct": 90.0})
        spawn_mock.assert_called_once()

    def test_bad_specs_refuse_at_the_seam_before_spawn(self):
        agency = Ranger(cwd=".")
        bad_specs = ["yes", 90, [("memory_pct", 90)], {},   # not dicts
                     {"mempct": 90},                        # unknown key
                     {"memory_pct": 0}, {"pids_pct": -5},   # not in (0,100]
                     {"memory_pct": 100.5}, {"pids_pct": 101},
                     {"memory_pct": "90"}, {"pids_pct": True}]  # not nums
        with mock.patch("ranger._engine._Popen") as spawn_mock:
            for bad in bad_specs:
                with pytest.raises(ValueError, match="capacity_check"):
                    agency.ask("hi", capacity_check=bad)
                with pytest.raises(ValueError, match="capacity_check"):
                    agency.quote("hi", capacity_check=bad)  # seam too
            spawn_mock.assert_not_called()      # refused BEFORE any spawn

    def test_with_config_policy_and_per_call_precedence(self, tmp_path):
        # with_config keeps the policy; a per-call dict fully replaces
        # it (whole-value replace, like child_limits); per-call None
        # CLEARS it for that call
        agency = Ranger(cwd=".")
        policy = agency.with_config(capacity_check={"memory_pct": 90.0})
        with self._cgroup(tmp_path, memory=self.NEAR_MEMORY), \
                mock.patch("ranger._engine._Popen",
                           return_value=fake_run("ok")):
            with pytest.raises(RangerCapacityError):
                policy.ask("hi")
            # per-call None = off for this call
            assert policy.ask("hi", capacity_check=None) == "ok"
            with pytest.raises(RangerCapacityError):
                policy.ask("hi")      # the with_config policy persists

    def test_async_twin_refuses_before_spawn(self, tmp_path):
        # ONE prep seam (law 1): the async transport is refused by the
        # same sensing, before its own spawn seam ever fires
        agency = Ranger(cwd=".")
        calls = []

        async def factory(*cmd, **kw):
            calls.append({"argv": list(cmd), "kwargs": kw})
            return self._FakeAsyncProc()

        with self._cgroup(tmp_path, memory=self.NEAR_MEMORY), \
                mock.patch(self.ASYNC_SPAWN, side_effect=factory):
            with pytest.raises(RangerCapacityError):
                asyncio.run(agency.ask_async(
                    "hi", capacity_check={"memory_pct": 90.0}))
        assert calls == []                       # no spawn ever happened

    class _FakeAsyncProc:
        returncode = 0

        async def communicate(self):
            return b"ok\n", b""


class TestGateEvidence:
    """until() must carry WHY the gate said what it said.

    Run 2 of the issue-#1 experiment: callers had to re-run the gate
    themselves to see a red outcome's stderr. last_gate fixes that:
    {"kind", "ok", "output"} — the mechanical verdict's own evidence.
    """

    def test_red_gate_until_carries_output_tail(self):
        agent = Ranger(cwd=".")
        popens = iter([
            fake_popen(1, communicate=[("", "AssertionError: missing __repr__")]),
            fake_popen(1, communicate=[("", "AssertionError: missing __repr__")]),
            fake_popen(1, communicate=[("", "AssertionError: missing __repr__")]),
        ])
        outs = [fake_run("step 1"), fake_run("r1"),
                fake_run("step 2"), fake_run("r2")]
        with mock.patch("ranger.subprocess.Popen", side_effect=lambda *a, **k: next(popens)), \
                mock.patch("ranger._engine._Popen", side_effect=outs):
            res = agent.until("add __repr__", gate_cmd="pytest", max_iter=2)
        assert res["achieved"] is False
        lg = res["last_gate"]
        assert lg["kind"] == "gate_cmd" and lg["ok"] is False
        assert "missing __repr__" in lg["output"]

    def test_precheck_green_carries_evidence_too(self):
        agent = Ranger(cwd=".")
        popens = iter([fake_popen(0, communicate=[("all good", "")])])
        with mock.patch("ranger.subprocess.Popen", side_effect=lambda *a, **k: next(popens)), \
                mock.patch("ranger._engine._Popen") as run_mock:
            res = agent.until("goal", gate_cmd="pytest", max_iter=2)
        assert res["already_green"] is True
        assert res["last_gate"] == {"kind": "gate_cmd", "ok": True,
                                    "output": "all good"}
        run_mock.assert_not_called()

    def test_gate_records_last_evidence_readonly(self):
        agent = Ranger(cwd=".")
        popens = iter([fake_popen(0, communicate=[("hello evidence", "")])])
        with mock.patch("ranger.subprocess.Popen", side_effect=lambda *a, **k: next(popens)):
            assert agent.gate("true") is True
        assert agent._gate_last == (True, "hello evidence")
