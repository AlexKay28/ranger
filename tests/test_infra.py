"""issue #72: infra-vs-substantive classification + widened backoff.

The ONE caller-side predicate `ranger.is_infra_failure()` answers
"is this infra (retryable, never the content's fault)?" for every
transient class the grow.py fleet hit at scale: capacity crashes
(SIGABRT / EAGAIN — issue #60), provider-side transport resets
(ECONNRESET and its phrasings — issue #72's new class) and
`RangerTimeout`. The transport retry loops pace ALL infra-classified
failures on the SAME escalating schedule (2.0 / 8.0 / 30.0 s) that
issue #60 pinned for capacity — one seam, one schedule; every other
failure keeps today's instant respawn and the final error after
retries is the same honest failure (law 3). All sleeps mocked, no
wall-clock sensitivity.
"""

import asyncio
import subprocess
from unittest import mock

import pytest

import ranger
from ranger import (Ranger, RangerError, RangerHarnessError, RangerTimeout,
                    RangerCapacityError)
from ranger._util import TRANSPORT_STDERR_MARKERS
from ranger._engine import _run_failed

from _fakes import FakePopen


def fake_run(stdout: str, stderr: str = "", returncode: int = 0):
    """Fake finished proc: the fields the sync Popen seam reads."""
    return FakePopen(stdout=stdout, stderr=stderr, returncode=returncode)


class TestIsInfraFailure:
    """The predicate's truth table — one check, no per-class branches."""

    def _ask_dying(self, stderr: str, returncode: int = 1):
        agent = Ranger(cwd=".")
        with mock.patch("ranger._engine._Popen",
                        return_value=fake_run("", stderr=stderr,
                                               returncode=returncode)):
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        return info.value

    def test_exported_and_in_all(self):
        assert "is_infra_failure" in ranger.__all__
        assert callable(ranger.is_infra_failure)

    def test_sigabrt_crash_is_infra(self):
        exc = self._ask_dying("", returncode=-6)
        assert exc.capacity is True and exc.transport is False
        assert ranger.is_infra_failure(exc) is True

    def test_eagain_stderr_is_infra(self):
        exc = self._ask_dying("Failed to start HTTP Client thread: EAGAIN")
        assert exc.capacity is True and exc.transport is False
        assert ranger.is_infra_failure(exc) is True

    def test_issue72_econnreset_evidence_line_is_infra(self):
        # verbatim from the issue: the model provider reset the socket
        exc = self._ask_dying(
            "Error: Transport: ECONNRESET: The socket connection was "
            "closed unexpectedly")
        assert exc.transport is True
        # capacity semantics un-regressed: a network reset is NOT the
        # #60 memcg/thread-exhaustion contract
        assert exc.capacity is False
        assert ranger.is_infra_failure(exc) is True

    def test_transport_marker_phrasings_each_classify(self):
        # ONE event, three phrasings — each must classify on its own
        for stderr in ("Error: Transport: ECONNRESET: boom",
                       "The socket connection was closed unexpectedly",
                       "read failed: Connection reset by peer"):
            exc = self._ask_dying(stderr)
            assert exc.transport is True, stderr
            assert ranger.is_infra_failure(exc) is True

    def test_transport_markers_are_frozen_and_lowercase(self):
        # pin the tuple exactly — a new member needs a defense line in
        # the _util comment, never a silent append
        assert TRANSPORT_STDERR_MARKERS == (
            "econnreset",
            "socket connection was closed unexpectedly",
            "connection reset by peer",
        )

    def test_transport_markers_match_case_insensitively(self):
        exc = self._ask_dying("FATAL: EConnReset during stream")
        assert exc.transport is True

    def test_timeout_is_infra(self):
        # a timeout says nothing about content quality: killed by the
        # clock, never judged — retryable, never a substantive verdict
        assert ranger.is_infra_failure(RangerTimeout("timed out")) is True

    def test_timeout_from_transport_is_infra(self):
        agent = Ranger(cwd=".", timeout=5)
        with mock.patch(
                "ranger._engine._Popen",
                side_effect=subprocess.TimeoutExpired(cmd="x", timeout=5)):
            with pytest.raises(RangerTimeout) as info:
                agent.ask("hello")
        assert ranger.is_infra_failure(info.value) is True

    def test_ordinary_nonzero_exit_is_not_infra(self):
        exc = self._ask_dying("boom", returncode=2)
        assert exc.capacity is False and exc.transport is False
        assert ranger.is_infra_failure(exc) is False

    def test_prompt_contract_error_is_not_infra(self):
        assert ranger.is_infra_failure(RangerError("unparseable verdict")) \
            is False

    def test_bare_harness_error_is_not_infra(self):
        # e.g. a missing CLI or schema drift — honest, unclassified
        assert ranger.is_infra_failure(RangerHarnessError("CLI not found")) \
            is False

    @pytest.mark.parametrize("exc", [
        ValueError("caller bug"),
        OSError("disk gone"),
        KeyError("missing"),
        RuntimeError("plain"),
    ])
    def test_non_ranger_exceptions_are_not_infra(self, exc):
        assert ranger.is_infra_failure(exc) is False

    def test_predicate_false_for_every_capacity_false_shape(self):
        # un-regression sweep: exceptions that today carry .capacity
        # False must NOT become infra through the back door
        for rc, stderr in ((1, "boom"), (2, "Error: invalid model id"),
                           (3, "unrecognized flag --nope")):
            exc = _run_failed("opencode", rc, stderr)
            assert exc.capacity is False and exc.transport is False
            assert ranger.is_infra_failure(exc) is False

    def test_capacity_refusal_is_infra_but_never_retried(self):
        """issue #63 pinned: the pre-spawn refusal is environment
        pressure — never a substantive verdict — so the predicate
        classifies it True WITH the documented caveat: the transport
        retry loops never see it (it is no RangerHarnessError), and a
        caller must pace it as shed-load, never an instant respawn."""
        exc = RangerCapacityError("cgroup past threshold")
        assert ranger.is_infra_failure(exc) is True
        assert not isinstance(exc, RangerHarnessError)
        assert getattr(exc, "capacity", False) is False
        assert getattr(exc, "transport", False) is False

    def test_no_infra_umbrella_attribute_exists(self):
        # defended shape: capacity/transport stay two honest machine
        # facts; the PREDICATE is the umbrella — no .infra attribute
        # triples the classification surface
        assert not hasattr(RangerHarnessError("x"), "infra")


class TestInfraBackoffSync:
    """The widened seam: ALL infra-classified failures pace the SAME
    escalating schedule issue #60 pinned (2.0 / 8.0 / 30.0 s); every
    other failure keeps today's instant respawn (law 3: pacing only,
    final error unchanged)."""

    ECONNRESET = ("Error: Transport: ECONNRESET: The socket connection "
                   "was closed unexpectedly")

    def test_transport_reset_paces_the_escalating_schedule(self):
        agent = Ranger(cwd=".", retries=3)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run("", stderr=self.ECONNRESET,
                                              returncode=1)] * 4), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        # 1 initial attempt + 3 retries, paced 2.0 → 8.0 → 30.0
        assert sleep_mock.call_args_list == [
            mock.call(2.0), mock.call(8.0), mock.call(30.0)]
        assert info.value.transport is True
        assert info.value.capacity is False

    def test_transport_backoff_caps_at_the_last_milestone(self):
        agent = Ranger(cwd=".", retries=5)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run("", stderr=self.ECONNRESET,
                                              returncode=1)] * 6), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerHarnessError):
                agent.ask("hello")
        assert sleep_mock.call_args_list == [
            mock.call(2.0), mock.call(8.0),
            mock.call(30.0), mock.call(30.0), mock.call(30.0)]

    def test_timeout_paces_the_same_schedule(self):
        agent = Ranger(cwd=".", timeout=5, retries=2)
        with mock.patch(
                "ranger._engine._Popen",
                side_effect=subprocess.TimeoutExpired(cmd="x", timeout=5)), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerTimeout) as info:
                agent.ask("hello")
        assert sleep_mock.call_args_list == [mock.call(2.0),
                                             mock.call(8.0)]
        assert ranger.is_infra_failure(info.value) is True

    def test_exhausted_transport_retries_raise_the_same_honest_error(self):
        # law 3: pacing never swallows exhaustion — final error keeps
        # today's class AND message
        agent = Ranger(cwd=".", retries=1)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run("", stderr=self.ECONNRESET,
                                              returncode=1)] * 2), \
                mock.patch("ranger._engine.time.sleep"):
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        assert type(info.value) is RangerHarnessError
        assert str(info.value) == (
            f"opencode run failed (exit 1):\n{self.ECONNRESET}")

    def test_transport_reset_recovers_after_the_pace(self):
        agent = Ranger(cwd=".", retries=2)
        with mock.patch(
                "ranger._engine._Popen",
                side_effect=[fake_run("", stderr=self.ECONNRESET,
                                      returncode=1),
                             fake_run("recovered")]), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            assert agent.ask("hello") == "recovered"
        assert sleep_mock.call_args_list == [mock.call(2.0)]

    def test_non_infra_failure_still_respawns_instantly(self):
        agent = Ranger(cwd=".", retries=2)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run("", stderr="x",
                                              returncode=1)] * 3), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        sleep_mock.assert_not_called()        # today's instant respawn
        assert ranger.is_infra_failure(info.value) is False

    def test_capacity_only_pacing_is_un_regressed(self):
        # the #60 schedule, byte for byte, for a pure capacity crash
        agent = Ranger(cwd=".", retries=3)
        with mock.patch("ranger._engine._Popen",
                        side_effect=[fake_run("", returncode=-6)] * 4), \
                mock.patch("ranger._engine.time.sleep") as sleep_mock:
            with pytest.raises(RangerHarnessError) as info:
                agent.ask("hello")
        assert sleep_mock.call_args_list == [
            mock.call(2.0), mock.call(8.0), mock.call(30.0)]
        assert info.value.capacity is True and info.value.transport is False


class _FakeAsyncProc:
    """Stands in for the proc asyncio.create_subprocess_exec returns."""

    pid = 4242

    def __init__(self, stderr=b"", returncode=0):
        self._err = stderr
        self.returncode = returncode

    async def communicate(self):
        return b"recovered\n", self._err

    async def wait(self):
        return self.returncode


class TestInfraBackoffAsync:
    """The async twin paces identically — one seam, one schedule."""

    ECONNRESET = ("Error: Transport: ECONNRESET: The socket connection "
                   "was closed unexpectedly").encode()

    def test_async_transport_reset_paces_the_same_schedule(self):
        agent = Ranger(model="m", cwd=".", retries=2)
        sleeps = []
        calls = []

        async def record_sleep(s):
            sleeps.append(s)

        async def reset_reset_good(*cmd, **kw):
            calls.append(1)
            crashing = len(calls) <= 2
            return _FakeAsyncProc(
                stderr=self.ECONNRESET, returncode=1 if crashing else 0)

        with mock.patch("asyncio.create_subprocess_exec",
                        side_effect=reset_reset_good), \
                mock.patch("asyncio.sleep", side_effect=record_sleep):
            assert asyncio.run(agent.ask_async("hi")) == "recovered"
        assert sleeps == [2.0, 8.0]

    def test_async_exhausted_transport_retries_raise_unchanged(self):
        agent = Ranger(model="m", cwd=".", retries=1)
        sleeps = []

        async def record_sleep(s):
            sleeps.append(s)

        async def always_reset(*cmd, **kw):
            return _FakeAsyncProc(stderr=self.ECONNRESET, returncode=1)

        with mock.patch("asyncio.create_subprocess_exec",
                        side_effect=always_reset), \
                mock.patch("asyncio.sleep", side_effect=record_sleep):
            with pytest.raises(RangerHarnessError) as info:
                asyncio.run(agent.ask_async("hi"))
        assert sleeps == [2.0]
        assert type(info.value) is RangerHarnessError
        assert info.value.transport is True
        assert info.value.capacity is False
