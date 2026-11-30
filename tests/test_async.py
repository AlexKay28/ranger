"""Async twins and par_map (issue #9) — fully mocked, no CLIs.

Pinned contracts:
- byte-identical argv between a sync command and its async twin (shared
  _prepare_run seam — async is a shell over the same contract, law 1);
- cancellation kills the CLI subprocess (same spirit as KeyboardInterrupt
  on the sync path);
- par_map: bounded concurrency, order alignment, honest per-item
  exceptions, up-front validation that spawns nothing on a bad spec.
"""

import asyncio
import inspect
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

import ranger
from ranger import Ranger, RangerError, RangerHarnessError, RangerTimeout

from _fakes import FakePopen, git_sub

RANGER_MOD = "ranger.subprocess"
SPAWN = "asyncio.create_subprocess_exec"
# the SYNC twin seam: the engine Popen transport (#24)
SYNC_SPAWN = "ranger._engine._Popen"


class FakeProc:
    """Stands in for the proc object asyncio.create_subprocess_exec gives."""

    pid = 4242

    def __init__(self, stdout=b"done\n", stderr=b"", returncode=0,
                 delay=None):
        self._out, self._err = stdout, stderr
        self.returncode = returncode
        self.delay = delay
        self.communicate_calls = 0
        self.killpg_calls = []

    async def communicate(self):
        self.communicate_calls += 1
        if self.delay is not None:
            await asyncio.sleep(self.delay)
        return self._out, self._err

    async def wait(self):
        return self.returncode


def make_exec_factory(stdout=b"done\n", stderr=b"", returncode=0,
                     delay=None):
    """Return (factory, calls) where factory records every spawn."""
    calls = []

    async def factory(*cmd, **kw):
        calls.append({"argv": list(cmd), "kwargs": kw})
        return FakeProc(stdout, stderr, returncode, delay)

    return factory, calls


def make_sync_run(stdout="done\n", stderr="", returncode=0):
    """Fake finished proc for the sync _Popen seam (communicate-based)."""
    return FakePopen(stdout=stdout, stderr=stderr, returncode=returncode)


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------- #
# the shared seam: async argv == sync argv, byte for byte

TWIN_CASES = [
    ("ask", ("What is in setup.py?",), {"agent": "ask"}),
    ("do", ("fix the build",), {"agent": "do"}),
    ("edit", ("setup.py", "add a comment"), None),   # needs a real target
    ("write", ("write a report",), {"agent": "write"}),
    ("search", ("where is DEFAULT_MODEL",), {"agent": "search"}),
    ("check", ("readme exists",), {"agent": "check"}),
]


class TestSharedSeam:
    def _sync_argv(self, agent, fn, *args, prompt_out):
        """Capture the argv the SYNC command produces."""
        with mock.patch(SYNC_SPAWN,
                        return_value=make_sync_run(stdout=prompt_out)):
            try:
                fn(*args)
            except RangerError:
                pass  # mocked answers may fail post-parsing; argv is the point
        return None

    def test_env_deny_rail_reaches_the_async_child_too(self):
        """issue #33: the async twin strips denied env names exactly like
        the sync transport — same _child_env seam, one rail, no fork."""
        agent = Ranger(cwd=".")
        agent.env_deny = ["RANGER_TEST_SECRET"]
        factory, calls = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory):
            run(agent.ask_async("hi"))
        child_env = calls[0]["kwargs"]["env"]
        assert "RANGER_TEST_SECRET" not in child_env

    def test_session_identity_strip_reaches_the_async_child_too(self):
        """issue #60 async twin: the orchestrator's own session id never
        reaches the spawned child — same _child_env seam, and an
        explicit env= overlay cannot smuggle it back."""
        agent = Ranger(cwd=".")
        with mock.patch.dict(os.environ,
                             {"OPENCODE_SESSION_ID": "orchestrator-sess"}):
            factory, calls = make_exec_factory()
            with mock.patch(SPAWN, side_effect=factory):
                run(agent.ask_async("hi", env={"OPENCODE_SESSION_ID": "_x"}))
        child_env = calls[0]["kwargs"]["env"]
        assert "OPENCODE_SESSION_ID" not in child_env

    def test_ask_do_search_argv_identical(self, tmp_path):
        sync_agent = Ranger(model="anthropic/claude-sonnet-4-5", cwd=".",
                            timeout=30, retries=0, memory=False)
        async_agent = Ranger(model="anthropic/claude-sonnet-4-5", cwd=".",
                             timeout=30, retries=0, memory=False)
        sync_argv = []

        def spy(cmd, **kw):
            sync_argv.append(list(cmd))
            return make_sync_run()

        with mock.patch(SYNC_SPAWN, side_effect=spy):
            sync_agent.ask("What is in setup.py?")
            sync_agent.do("fix the build")
            sync_agent.search("where is DEFAULT_MODEL")

        factory, calls = make_exec_factory(stdout=b"YES\n")

        async def scenario():
            await async_agent.ask_async("What is in setup.py?")
            await async_agent.do_async("fix the build")
            await async_agent.search_async("where is DEFAULT_MODEL")

        with mock.patch(SPAWN, side_effect=factory):
            run(scenario())

        assert [c["argv"] for c in calls] == sync_argv
        for argv in sync_argv:
            assert argv[0] == "opencode" and "run" in argv

    def test_write_edit_async_prompt_contracts_match_sync_shape(self, tmp_path):
        """Same generalized prompts — differing only in generated file ids."""
        sync_agent = Ranger(model="m", cwd=".", memory=False)
        async_agent = Ranger(model="m", cwd=".", memory=False)
        target = tmp_path / "t.py"
        target.write_text("x = 1\n", encoding="utf-8")
        sync_prompts = {}

        def spy(cmd, **kw):
            sync_prompts.setdefault("_n", 0)
            sync_prompts["_n"] += 1
            sync_prompts[sync_prompts["_n"]] = cmd[-1]
            return make_sync_run()

        with mock.patch(SYNC_SPAWN, side_effect=spy):
            try:
                sync_agent.write("a task", tmp_path / "a.md")
            except RangerError:
                pass
            try:
                sync_agent.edit(target, "double it")
            except RangerError:
                pass

        factory, calls = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory):
            try:
                run(async_agent.write_async("a task", tmp_path / "b.md"))
            except RangerError:
                pass
            try:
                run(async_agent.edit_async(target, "double it"))
            except RangerError:
                pass

        # write: task text and output path resolve identically modulo the
        # user-provided path; edit: the frozen template is identical
        w_sync, e_sync = sync_prompts[1], sync_prompts[2]
        w_async, e_async = calls[0]["argv"][-1], calls[1]["argv"][-1]
        assert w_async.replace("b.md", "a.md") == w_sync
        assert e_async == e_sync

    def test_prepare_run_is_the_literal_shared_seam(self):
        agent = Ranger(model="anthropic/claude-sonnet-4-5", cwd=".")
        sync_prep = agent._prepare_run("hi", "ask", {})
        async_prep = agent._prepare_run("hi", "ask", {})
        assert sync_prep["cmd"] == async_prep["cmd"]
        assert inspect.ismethod(agent._run)
        assert inspect.iscoroutinefunction(agent._run_async)

    def test_pure_labels_stay_session_free_async(self):
        agent = Ranger(model="m", session="keep-me", cwd=".")
        factory, calls = make_exec_factory(stdout=b"YES\n")
        with mock.patch(SPAWN, side_effect=factory):
            assert run(agent.check_async("readme exists")) is True
        argv = calls[0]["argv"]
        assert "keep-me" not in argv and "--session" not in argv

    def test_dialogue_labels_recall_sessions_async(self):
        agent = Ranger(model="m", session="keep-me", cwd=".")
        factory, calls = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory):
            run(agent.ask_async("hello"))
        assert "keep-me" in calls[0]["argv"]

    def test_unknown_option_raises_before_any_spawn(self):
        agent = Ranger(cwd=".")
        factory, calls = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory):
            with pytest.raises(TypeError, match="unknown run option"):
                run(agent.ask_async("hi", bogus=True))
        assert calls == []


class TestRunAsyncBehavior:
    def test_answer_and_memory_and_stats(self):
        agent = Ranger(model="m", cwd=".", stats=True)
        stdout = ("{\"part\": {\"type\": \"text\", \"text\": \"hi there\", "
                  "\"time\": {\"start\": 1, \"end\": 3001}}, "
                  "\"sessionID\": \"sess-7\"}\n").encode()
        factory, calls = make_exec_factory(stdout=stdout)
        with mock.patch(SPAWN, side_effect=factory):
            answer = run(agent.ask_async("hello"))
        assert answer == "hi there"
        assert agent.context[-1] == {"role": "assistant", "content": "hi there"}
        assert agent.last["session"] == "sess-7"
        assert agent.last["label"] == "ask"
        assert agent.last["model_s"] == 3.0

    def test_nonzero_exit_is_harness_error(self):
        agent = Ranger(model="m", cwd=".")
        factory, _ = make_exec_factory(stderr=b"boom", returncode=3)
        with mock.patch(SPAWN, side_effect=factory):
            with pytest.raises(RangerHarnessError, match="exit 3"):
                run(agent.ask_async("hi"))

    def test_timeout_raises_rangertimeout_and_kills(self):
        agent = Ranger(model="m", cwd=".", timeout=0.05)
        factory, _ = make_exec_factory(delay=30)
        with mock.patch(SPAWN, side_effect=factory):
            with mock.patch("os.killpg") as killpg:
                with pytest.raises(RangerTimeout, match="timed out"):
                    run(agent.ask_async("hi"))
        assert killpg.called

    def test_transport_retries_are_honored(self):
        agent = Ranger(model="m", cwd=".", retries=1)
        # first spawn fails (nonzero exit), second succeeds
        factory, calls = make_exec_factory(stderr=b"flaky", returncode=2)
        good, _ = make_exec_factory()

        async def flaky_then_good(*cmd, **kw):
            if len(calls) == 0:
                calls.append(1)
                return FakeProc(stderr=b"flaky", returncode=2)
            return await good(*cmd, **kw)

        with mock.patch(SPAWN, side_effect=flaky_then_good):
            assert run(agent.ask_async("hi")) == "done"

    def test_capacity_crash_is_classified_and_paced_async(self):
        """issue #60 async twin: a SIGABRT child (exit -6) raises a
        capacity-flagged RangerHarnessError and the retry loop sleeps
        the SAME fixed escalating schedule as the sync transport
        (2.0 / 8.0 / 30.0 s). Mocked sleep only — no wall-clock."""
        agent = Ranger(model="m", cwd=".", retries=2)
        sleeps = []
        calls = []

        async def record_sleep(s):
            sleeps.append(s)

        async def die_die_good(*cmd, **kw):
            calls.append(1)
            crashing = len(calls) <= 2
            return FakeProc(stdout=b"" if crashing else b"done",
                            returncode=-6 if crashing else 0)

        with mock.patch(SPAWN, side_effect=die_die_good), \
                mock.patch("asyncio.sleep", side_effect=record_sleep):
            assert run(agent.ask_async("hi")) == "done"
        assert sleeps == [2.0, 8.0]

    def test_capacity_stderr_signature_classified_async(self):
        agent = Ranger(model="m", cwd=".")

        async def thread_died(*cmd, **kw):
            return FakeProc(
                stderr=b"Failed to start HTTP Client thread: EAGAIN",
                returncode=1)

        with mock.patch(SPAWN, side_effect=thread_died):
            with pytest.raises(RangerHarnessError) as info:
                run(agent.ask_async("hi"))
        assert info.value.capacity is True

    def test_ordinary_failure_not_classified_and_respawns_instantly(self):
        agent = Ranger(model="m", cwd=".", retries=1)
        sleeps = []

        async def record_sleep(s):
            sleeps.append(s)

        factory, _ = make_exec_factory(stderr=b"boom", returncode=3)

        with mock.patch("asyncio.sleep", side_effect=record_sleep):
            with pytest.raises(RangerHarnessError) as info:
                with mock.patch(SPAWN, side_effect=factory):
                    run(agent.ask_async("hi"))
        # today's behavior preserved: no backoff, no classification
        assert sleeps == []
        assert info.value.capacity is False

    def test_schema_drift_is_refused_and_retried_async(self):
        """Issue #32 async twin: non-empty-but-unrecognized JSONL raises
        RangerHarnessError inside the async retry loop, then recovers."""
        agent = Ranger(model="m", cwd=".", stats=True, retries=1,
                       memory=False)
        drift = ('{"kind":"session.begin","sid":"s"}\n').encode()
        good = ('{"sessionID":"sess-7","part":{"type":"text",'
                '"text":"done"}}\n').encode()
        calls = []
        good2, _ = make_exec_factory(stdout=good)

        async def drift_then_good(*cmd, **kw):
            calls.append(1)
            if len(calls) == 1:
                return FakeProc(stdout=drift)
            return await good2(*cmd, **kw)

        with mock.patch(SPAWN, side_effect=drift_then_good):
            assert run(agent.ask_async("hi")) == "done"
        assert len(calls) == 2                # 1 drift attempt + 1 retry

    def test_codex_schema_drift_is_refused_and_retried_async(self):
        """Audit fix async twin: codex always emits --json events; a
        drifted stream with ZERO recognition raises RangerHarnessError
        inside the async retry loop, then a valid stream recovers."""
        agent = Ranger(model="m", backend="codex", cwd=".", retries=1,
                       memory=False)
        drift = ('{"kind":"session.begin","sid":"c"}\n').encode()
        good = ('{"type":"thread.started","thread_id":"th-1"}\n'
                '{"type":"item.completed","item":{"type":"agent_message",'
                '"text":"done"}}\n').encode()
        calls = []
        good2, _ = make_exec_factory(stdout=good)

        async def drift_then_good(*cmd, **kw):
            calls.append(1)
            if len(calls) == 1:
                return FakeProc(stdout=drift)
            return await good2(*cmd, **kw)

        with mock.patch(SPAWN, side_effect=drift_then_good):
            assert run(agent.ask_async("hi")) == "done"
        assert len(calls) == 2                # 1 drift attempt + 1 retry

    def test_missing_cli_is_harness_error_with_install_hint(self):
        agent = Ranger(model="m", cwd=".", backend="claude")

        async def missing(*cmd, **kw):
            raise FileNotFoundError(cmd[0])

        with mock.patch(SPAWN, side_effect=missing):
            with pytest.raises(RangerHarnessError, match="claude CLI not found"):
                run(agent.ask_async("hi"))

    def test_cancellation_kills_subprocess_and_propagates(self):
        agent = Ranger(model="m", cwd=".")
        factory, _ = make_exec_factory(delay=30)

        async def scenario():
            task = asyncio.ensure_future(agent.ask_async("slow one"))
            await asyncio.sleep(0.05)   # let it spawn and block
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        with mock.patch(SPAWN, side_effect=factory):
            with mock.patch("os.killpg") as killpg:
                run(scenario())
        assert killpg.called

    def test_check_async_verdict_grammar(self):
        agent = Ranger(model="m", cwd=".")
        yes = make_exec_factory(stdout=b"YES\nit exists\n")
        no = make_exec_factory(stdout=b"NO\n")
        bad = make_exec_factory(stdout=b"YES\nNO\n")
        garble = make_exec_factory(stdout=b"maybe?\n")
        with mock.patch(SPAWN, side_effect=yes[0]):
            assert run(agent.check_async("readme exists")) is True
        with mock.patch(SPAWN, side_effect=no[0]):
            assert run(agent.check_async("readme exists")) is False
        with mock.patch(SPAWN, side_effect=bad[0]):
            with pytest.raises(RangerError, match="contradictory"):
                run(agent.check_async("readme exists"))
        with mock.patch(SPAWN, side_effect=garble[0]):
            with pytest.raises(RangerError, match="parse a YES/NO"):
                run(agent.check_async("readme exists"))

    def test_check_async_evidence_opt_in(self):
        agent = Ranger(model="m", cwd=".")
        factory, calls = make_exec_factory(
            stdout=b"YES\nasync pins the evidence line\n")
        # OFF by default: byte-identical bare bool, today's contract
        with mock.patch(SPAWN, side_effect=factory):
            assert run(agent.check_async("readme exists")) is True
        # opted in: the same evidence dict shape as check()
        with mock.patch(SPAWN, side_effect=factory):
            assert run(agent.check_async("readme exists",
                                        evidence=True)) == {
                "ok": True, "evidence": "async pins the evidence line"}
        # non-bool evidence rejects at the seam, before any spawn
        factory2, calls2 = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory2):
            with pytest.raises(ValueError,
                               match="evidence must be a bool"):
                run(agent.check_async("readme exists", evidence="yes"))
        assert calls2 == []

    def test_write_async_missing_file_raises(self, tmp_path):
        agent = Ranger(model="m", cwd=".")
        factory, _ = make_exec_factory(stdout=b"all done\n")
        with mock.patch(SPAWN, side_effect=factory):
            with pytest.raises(RangerError, match="did not write"):
                run(agent.write_async("report", tmp_path / "nope.md"))

    def test_edit_async_unmodified_target_raises(self, tmp_path):
        target = tmp_path / "t.py"
        target.write_text("x = 1\n", encoding="utf-8")
        agent = Ranger(model="m", cwd=".")
        factory, _ = make_exec_factory(stdout=b"edited\n")
        with mock.patch(SPAWN, side_effect=factory):
            with pytest.raises(RangerError, match="did not modify"):
                run(agent.edit_async(target, "double it"))

    def test_edit_async_content_digest_matches_sync_verdicts(self, tmp_path):
        """Issue #48 twin parity: the twins share _edit_spec/_edit_after,
        so a touch-only run is refused and a genuine change inside one
        timestamp tick passes — byte-for-byte the sync verdicts."""
        target = tmp_path / "t.py"
        target.write_text("x = 1\n", encoding="utf-8")
        baseline_ns = target.stat().st_mtime_ns
        agent = Ranger(model="m", cwd=".")

        async def touch_only(*cmd, **kw):
            os.utime(target, ns=(baseline_ns, baseline_ns + 10**9))
            return FakeProc(b"done, edited for sure\n")

        with mock.patch(SPAWN, side_effect=touch_only):
            with pytest.raises(RangerError, match="did not modify"):
                run(agent.edit_async(target, "double it"))

        async def change_same_tick(*cmd, **kw):
            target.write_text("x = 2\n", encoding="utf-8")
            os.utime(target, ns=(baseline_ns, baseline_ns))  # same tick
            return FakeProc(b"edited\n")

        with mock.patch(SPAWN, side_effect=change_same_tick):
            assert run(agent.edit_async(target, "double it")) == "edited"

    def test_async_twins_enforce_the_cwd_relative_rail_forms(self, tmp_path):
        """Audit fix twins: a cwd-relative deny glob refused edit_async
        and write_async before any spawn — the shared _edit_spec/
        _write_spec seam passes root, so the twins cannot bypass it."""
        secret = tmp_path / "secrets" / "x.py"
        secret.parent.mkdir()
        secret.write_text("k=v\n", encoding="utf-8")
        agent = Ranger(cwd=tmp_path, deny=["secrets/**"])
        factory, calls = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory):
            with pytest.raises(RangerError, match="denied"):
                run(agent.edit_async("secrets/x.py", "bump"))
            with pytest.raises(RangerError, match="denied"):
                run(agent.write_async("report", path="secrets/out.md"))
        assert calls == []               # neither twin ever spawned

    def test_no_spinner_side_effects_on_stderr(self, capsys):
        agent = Ranger(model="m", cwd=".")
        factory, _ = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory):
            run(agent.ask_async("hi"))
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err == ""


# --------------------------------------------------------------------- #
# par_map

class TestParMapContracts:
    def test_results_stay_aligned_with_input_order(self):
        agent = Ranger(model="m", cwd=".")

        async def factory(*cmd, **kw):
            prompt = cmd[-1]
            await asyncio.sleep(0.02 if "second" in prompt else 0)
            return FakeProc(stdout=f"out:{prompt}".encode())

        calls = [
            {"method": "ask", "args": ["first"]},
            {"method": "ask", "args": ["second"]},
            {"method": "search", "args": ["third"]},
        ]
        with mock.patch(SPAWN, side_effect=factory):
            results = run(agent.par_map(calls, max_concurrency=3))
        assert results[0] == "out:first"
        assert results[1] == "out:second"
        assert results[2].startswith("out:")

    def test_per_item_failure_isolation_no_swallowing(self):
        agent = Ranger(model="m", cwd=".")

        async def factory(*cmd, **kw):
            prompt = cmd[-1]
            if "bomb" in prompt:
                return FakeProc(stderr=b"kaput", returncode=9)
            return FakeProc(stdout=b"fine")

        calls = [
            {"method": "ask", "args": ["good one"]},
            {"method": "ask", "args": ["bomb"]},
            {"method": "check", "args": ["anything"]},
        ]
        with mock.patch(SPAWN, side_effect=factory):
            results = run(agent.par_map(calls, max_concurrency=3))
        assert results[0] == "fine"
        assert isinstance(results[1], RangerHarnessError)
        assert "exit 9" in str(results[1])
        # check parses "fine" as a non-verdict → its error is preserved too
        assert isinstance(results[2], RangerError)

    def test_bounded_concurrency_is_enforced(self):
        agent = Ranger(model="m", cwd=".")
        peak = 0
        active = 0

        async def factory(*cmd, **kw):
            nonlocal peak, active
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.03)
            active -= 1
            return FakeProc(stdout=b"ok")

        calls = [{"method": "ask", "args": [f"c{i}"]} for i in range(7)]
        with mock.patch(SPAWN, side_effect=factory):
            results = run(agent.par_map(calls, max_concurrency=2))
        assert peak == 2, f"semaphore leaked concurrency: peak {peak}"
        assert all(r == "ok" for r in results)

    def test_max_concurrency_one_serializes(self):
        agent = Ranger(model="m", cwd=".")
        active = peak = 0

        async def factory(*cmd, **kw):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return FakeProc(stdout=b"ok")

        calls = [{"method": "ask", "args": [f"c{i}"]} for i in range(4)]
        with mock.patch(SPAWN, side_effect=factory):
            run(agent.par_map(calls, max_concurrency=1))
        assert peak == 1

    def test_agent_key_routes_to_another_ranger(self):
        a = Ranger(model="m1", cwd=".")
        b = Ranger(model="m2", cwd=".")
        factory, calls = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory):
            results = run(a.par_map([
                {"agent": b, "method": "ask", "args": ["to B"]},
                {"method": "ask", "args": ["to A"]},
            ], max_concurrency=2))
        assert all(r == "done" for r in results)
        models = {c["argv"][c["argv"].index("--model") + 1] for c in calls}
        assert models == {"m1", "m2"}

    def test_bad_specs_raise_before_any_spawn(self):
        agent = Ranger(model="m", cwd=".")
        factory, calls = make_exec_factory()

        cases = [
            "not-a-list",
            [{"method": "nope", "args": []}],
            [{"method": "ask", "args": "not-a-list"}],
            [{"method": "ask", "kwargs": 42}],
            [{"method": "ask", "agent": object()}],
            [["not", "a", "dict"]],
        ]
        with mock.patch(SPAWN, side_effect=factory):
            for bad in cases:
                with pytest.raises((TypeError, ValueError)):
                    run(agent.par_map(bad, max_concurrency=2))
            with pytest.raises(ValueError, match="max_concurrency"):
                run(agent.par_map([{"method": "ask", "args": ["x"]}],
                                  max_concurrency=0))
        assert calls == [], "a bad spec must not spawn a single CLI"

    def test_empty_calls_map_to_empty_results(self):
        agent = Ranger(model="m", cwd=".")
        assert run(agent.par_map([])) == []

    def test_cancellation_of_par_map_kills_children(self):
        agent = Ranger(model="m", cwd=".")
        factory, _ = make_exec_factory(delay=30)

        async def scenario():
            task = asyncio.ensure_future(agent.par_map(
                [{"method": "ask", "args": ["x"]} for _ in range(3)],
                max_concurrency=3))
            await asyncio.sleep(0.05)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        with mock.patch(SPAWN, side_effect=factory):
            with mock.patch("os.killpg") as killpg:
                run(scenario())
        assert killpg.called

    def test_twin_method_whitelist_is_pinned(self):
        # issue #20: the bounded loop twins until/resolve joined the
        # vocabulary; fix stays OUT (no async twin — see docs/API.md)
        assert ranger._ASYNC_TWIN_METHODS == frozenset(
            {"ask", "do", "write", "edit", "search", "check",
             "until", "resolve"})
        for name in ranger._ASYNC_TWIN_METHODS:
            assert inspect.iscoroutinefunction(getattr(Ranger, f"{name}_async"))


class TestTwinsDoNotForkControlFlow:
    def test_sync_methods_still_use_run_not_run_async(self):
        # the sync core must not secretly run the async machinery
        for name in ("ask", "do", "write", "edit", "search", "check"):
            method = inspect.getsource(getattr(Ranger, name))
            assert "_run(" in method, f"sync {name} lost the _run seam"
            assert "_run_async" not in method, \
                f"sync {name} must stay on the sync seam"

    def test_twin_docstrings_distinguish_the_seam(self):
        for name in ranger._ASYNC_TWIN_METHODS:
            twin = getattr(Ranger, f"{name}_async")
            assert "twin" in twin.__doc__


# --------------------------------------------------------------------- #
# par_map loop vocabulary: until/resolve fan-out (issue #20)

class TestParMapLoopVocabulary:
    """A loop spec like {"method": "until", "args": [goal],
    "kwargs": {"gate_cmd": ...}} dispatches to until_async() with one
    aligned slot per input — driving the twins, not a fork of them."""

    def test_per_item_isolation_one_failing_loop_does_not_sink_siblings(self):
        """One loop that raises leaves an exception INSTANCE in its own
        slot; the siblings' full result dicts survive (existing par_map
        item semantics — never a gather-wide cancellation). The goal
        rides the ask prompt, so the bomb is planted on the round's
        first model call."""
        agent = Ranger()

        async def _ask(prompt, **kw):
            if "bomb" in prompt:
                raise RuntimeError("kaput")
            return "a step"

        async def _do(goal, **ov):
            return "did it"

        # per-command gate counter: deterministic under any interleaving
        counts = {}

        def _gate(cmd, **kw):
            counts[cmd] = counts.get(cmd, 0) + 1
            return counts[cmd] == 3        # red pre-check, red round, green

        calls = [
            {"method": "until", "args": ["good goal"],
             "kwargs": {"gate_cmd": "pytest"}},
            {"method": "until", "args": ["bomb goal"],
             "kwargs": {"gate_cmd": "flaky"}},
            {"method": "resolve", "args": ["another"],
             "kwargs": {"gate_cmd": "lint"}},
        ]
        with mock.patch.object(Ranger, "gate", side_effect=_gate), \
             mock.patch.object(Ranger, "ask_async", side_effect=_ask), \
             mock.patch.object(Ranger, "do_async", side_effect=_do), \
             mock.patch.object(Ranger, "_run_async",
                               return_value="1. plan step"):
            results = run(agent.par_map(calls, max_concurrency=3))
        assert isinstance(results[1], RuntimeError) and \
            "kaput" in str(results[1])
        assert results[0]["achieved"] is True
        assert results[0]["iterations"] == 2
        assert results[0]["steps"] == ["a step", "a step"]
        assert results[2]["status"] == "PASS"

    def test_dispatch_parity_equals_direct_twin_calls(self):
        """The per-item result dict equals what until_async/resolve_async
        return for the same fakes — par_map is transport around the
        twins, never a fork of their contracts (law 1)."""
        agent = Ranger()
        until_agent = Ranger()
        resolve_agent = Ranger()
        counts = {}

        def _gate(cmd, **kw):
            # "a" = until's gate_cmd, "b" = resolve's: per-item counters,
            # deterministic whether the loops run serially or interleaved
            counts[cmd] = counts.get(cmd, 0) + 1
            return counts[cmd] == 3        # red pre, red round 1, green

        with mock.patch.object(Ranger, "gate", side_effect=_gate), \
             mock.patch.object(Ranger, "ask_async",
                               side_effect=lambda p, **kw: "a step"), \
             mock.patch.object(Ranger, "do_async",
                               side_effect=lambda g, **ov: f"did {g}"), \
             mock.patch.object(Ranger, "_run_async",
                               return_value="1. plan step"):
            direct_until = run(until_agent.until_async(
                "make tests green", max_iter=5, gate_cmd="a"))
            direct_resolve = run(resolve_agent.resolve_async(
                "make tests green", max_iter=5, gate_cmd="b"))
            results = run(agent.par_map([
                {"method": "until", "args": ["make tests green"],
                 "kwargs": {"max_iter": 5, "gate_cmd": "c"}},
                {"method": "resolve", "args": ["make tests green"],
                 "kwargs": {"max_iter": 5, "gate_cmd": "d"}},
            ], max_concurrency=2))
        assert results[0] == direct_until
        assert results[1] == direct_resolve
        assert all(r["iterations"] == 2 for r in results)

    def test_loop_economics_one_ask_one_do_one_gate_per_round(self):
        """Pinned per item: while iterating, each round is exactly 1
        ask + 1 do + 1 gate (plus the twin's own one-gate pre-check) —
        until_async drives that; par_map only supplies the slot."""
        agent = Ranger()

        async def _do(goal, **ov):
            counts["rounds"] += 1
            return "worked"

        counts = {"rounds": 0}

        def _gate(cmd, **kw):
            counts["gates"] = counts.get("gates", 0) + 1
            return counts["gates"] > 3      # red pre-check + 3 red rounds

        with mock.patch.object(Ranger, "gate", side_effect=_gate), \
             mock.patch.object(Ranger, "ask_async",
                               side_effect=lambda p, **kw: "a step") as ask, \
             mock.patch.object(Ranger, "do_async", side_effect=_do) as do:
            res = run(agent.par_map([
                {"method": "until", "args": ["goal"],
                 "kwargs": {"gate_cmd": "pytest", "max_iter": 5}},
            ], max_concurrency=1))
        assert res[0]["achieved"] is True and res[0]["iterations"] == 3
        assert ask.await_count == 3          # one ask per round
        assert do.await_count == 3           # one do per round
        assert counts["gates"] == 4         # pre-check + one per round

    def test_malformed_loop_kwargs_refuse_before_any_execution(self):
        """Law 5 at the boundary: bad max_iter/token_budget in a loop
        spec raises at par_map() call time — NOT an exception instance
        in a result slot — and spawns nothing."""
        agent = Ranger(model="m", cwd=".")
        factory, calls = make_exec_factory()

        specs = [
            [{"method": "until", "args": ["g"],
              "kwargs": {"max_iter": "x", "gate_cmd": "true"}}],
            [{"method": "resolve", "args": ["g"],
              "kwargs": {"token_budget": -1, "gate_cmd": "true"}}],
            [{"method": "until", "args": ["g"], "kwargs": {"max_iter": True}}],
        ]
        with mock.patch(SPAWN, side_effect=factory), \
             mock.patch.object(Ranger, "gate") as gate, \
             mock.patch.object(Ranger, "ask_async") as ask, \
             mock.patch.object(Ranger, "do_async") as do:
            for bad in specs:
                with pytest.raises(ValueError, match="calls\\[0\\]"):
                    run(agent.par_map(bad, max_concurrency=2))
        assert calls == []
        gate.assert_not_called()
        ask.assert_not_awaited()
        do.assert_not_awaited()

    def test_fix_spec_is_refused_it_has_no_async_twin(self):
        agent = Ranger(model="m", cwd=".")
        with pytest.raises(ValueError, match="method must be one of"):
            run(agent.par_map([{"method": "fix", "args": ["bug"]}]))
        assert "fix" not in ranger._ASYNC_TWIN_METHODS

    def test_mixed_fan_out_ask_until_resolve_in_one_call(self):
        """The real workflow: single-shot and whole loops side by side,
        one aligned slot each, all completing (issue #20's headline)."""
        agent = Ranger()
        counts = {}

        def _gate(cmd, **kw):
            counts[cmd] = counts.get(cmd, 0) + 1
            return counts[cmd] == 3        # red pre, red round 1, green

        async def factory(*cmd, **kw):
            return FakeProc(stdout=b"an answer")

        async def _ask(prompt, **kw):
            # the until round's ask vs the par_map ask item
            if "Name ONE concrete" in prompt:
                return "a step"
            return "an answer"

        with mock.patch.object(Ranger, "gate", side_effect=_gate), \
             mock.patch(SPAWN, side_effect=factory), \
             mock.patch.object(Ranger, "ask_async", side_effect=_ask), \
             mock.patch.object(Ranger, "_run_async",
                               return_value="1. plan step"):
            results = run(agent.par_map([
                {"method": "ask", "args": ["list failing checks"]},
                {"method": "until", "args": ["fix the parser"],
                 "kwargs": {"gate_cmd": "pytest", "max_iter": 3}},
                {"method": "resolve", "args": ["cover parse()"],
                 "kwargs": {"gate_cmd": "lint", "max_iter": 3}},
            ], max_concurrency=3))
        assert results[0] == "an answer"
        assert results[1]["achieved"] is True
        assert results[2]["status"] == "PASS"


# --------------------------------------------------------------------- #
# costs ledger on the async path (issue #6, shared with the sync path)

# --------------------------------------------------------------------- #
# async loop twins: until_async / resolve_async (issue #19)

class TestUntilAsyncTwin:
    """Same result dicts, same economics as until() — the rounds ride
    ask_async/do_async while the gate_cmd stays the BLOCKING sync
    seam (patched Ranger.gate), pinned here so the twin can never
    fork the loop contracts (laws 1/3)."""

    def _twins(self, agent):
        """(ask, do) ASYNC side effects sharing the sync mocks' shape."""
        async def _ask(prompt, **kw):
            return "a step"

        async def _do(goal, **ov):
            return "did the step"
        return _ask, _do

    def test_green_result_dict_matches_sync_byte_for_byte(self):
        agent = Ranger()
        sync_agent = Ranger()
        # both loops: one red pre-check, one red round, one green round
        gates = iter([False, False, True])
        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: next(gates)), \
             mock.patch.object(Ranger, "ask",
                               side_effect=lambda p, **kw: "a step"), \
             mock.patch.object(Ranger, "do",
                               side_effect=lambda p, **kw: "did the step"):
            sync_res = sync_agent.until("make tests green", max_iter=5,
                                        gate_cmd="true")
        gates = iter([False, False, True])
        _ask, _do = self._twins(agent)
        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: next(gates)), \
             mock.patch.object(Ranger, "ask_async", side_effect=_ask), \
             mock.patch.object(Ranger, "do_async", side_effect=_do):
            async_res = run(agent.until_async("make tests green", max_iter=5,
                                              gate_cmd="true"))
        assert async_res == sync_res
        assert set(async_res) == {"achieved", "iterations", "steps",
                                 "report", "last_gate"}
        assert async_res["iterations"] == 2

    def test_red_result_dict_matches_sync_byte_for_byte(self):
        agent = Ranger()
        with mock.patch.object(Ranger, "check",
                               side_effect=lambda c, **ov: False), \
             mock.patch.object(Ranger, "ask",
                               side_effect=lambda p, **kw: "a step"), \
             mock.patch.object(Ranger, "do",
                               side_effect=lambda p, **kw: "did the step"):
            sync_res = agent.until("impossible goal", max_iter=2)
        async def _ask(prompt, **kw):
            return "a step"

        async def _do(goal, **ov):
            return "did the step"

        async def _check(condition, **ov):
            return False
        with mock.patch.object(Ranger, "check_async", side_effect=_check), \
             mock.patch.object(Ranger, "ask_async", side_effect=_ask), \
             mock.patch.object(Ranger, "do_async", side_effect=_do):
            async_res = run(agent.until_async("impossible goal", max_iter=2))
        assert async_res == sync_res == {
            "achieved": False, "iterations": 2,
            "steps": ["a step", "a step"], "report": "did the step",
            "last_gate": {"kind": "check", "ok": False, "output": ""}}
        assert "budget_exhausted" not in async_res

    def test_loop_economics_one_do_one_gate_per_round(self):
        """Pinned: a round is exactly 1 ask_async + 1 do_async + 1
        (blocking, sync) gate; the pre-check is one more gate."""
        agent = Ranger()
        with mock.patch.object(
                Ranger, "gate", side_effect=[False, False, False, True]) \
                as gate, \
             mock.patch.object(Ranger, "ask_async",
                               side_effect=lambda p, **kw: "a step") as ask, \
             mock.patch.object(Ranger, "do_async",
                               side_effect=lambda p, **kw: "worked") as do:
            res = run(agent.until_async("goal", max_iter=5, gate_cmd="true"))
        assert res["achieved"] is True and res["iterations"] == 3
        assert ask.await_count == 3
        assert do.await_count == 3
        assert gate.call_count == 4          # pre-check + 3 rounds

    def test_memoryless_do_prompt_keeps_full_goal_and_gate_diag(self):
        """issue #41 pinned on the twin: the async round builds the do()
        prompt from the SAME frozen `_exec_prompt` as the sync round —
        complete multi-line goal + planned step, and on retries the
        latest gate diagnostic — so until_async() cannot fork the
        execution-prompt shape even with memory=False."""
        agent = Ranger(memory=False, timeout=30)
        goal = ("Create parser.py with parse(s) and tests/test_parser.py "
                "with coverage\nfor the empty-input edge case.")
        step = "create the requested files"
        gate_diag = ("1 FAILED tests/test_parser.py::test_empty\n"
                     "  AssertionError: assert parse('') == []")
        do_prompts = []
        gate_flags = iter([False, False, True])    # red pre, red 1, green

        def fake_gate(cmd, timeout=None):
            ok = next(gate_flags)
            if not ok:
                agent._gate_last = (False, gate_diag)   # evidence seam
            return ok

        async def _ask(prompt, **ov):
            return step

        async def _do(prompt, **ov):
            do_prompts.append(prompt)
            return "did the step"

        with mock.patch.object(Ranger, "gate", side_effect=fake_gate), \
             mock.patch.object(Ranger, "ask_async", side_effect=_ask), \
             mock.patch.object(Ranger, "do_async", side_effect=_do):
            res = run(agent.until_async(goal, max_iter=3,
                                        gate_cmd="python -m pytest -q"))
        assert res["achieved"] is True and res["iterations"] == 2
        assert res["steps"] == [step, step]          # one-liners unchanged
        assert len(do_prompts) == 2
        assert goal in do_prompts[0] and step in do_prompts[0]
        assert gate_diag not in do_prompts[0]       # round 1 has no prior
        assert goal in do_prompts[1] and step in do_prompts[1]
        assert gate_diag in do_prompts[1]           # retry sees the evidence

    def test_until_async_uses_only_the_twin_transports(self):
        """The async twin must not silently drive sync spawns."""
        agent = Ranger()
        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: False), \
             mock.patch.object(Ranger, "ask") as sync_ask, \
             mock.patch.object(Ranger, "do") as sync_do, \
             mock.patch.object(Ranger, "ask_async",
                               side_effect=lambda p, **kw: "s"), \
             mock.patch.object(Ranger, "do_async",
                               side_effect=lambda p, **kw: "r"):
            res = run(agent.until_async("goal", max_iter=1, gate_cmd="x"))
        assert res["achieved"] is False
        sync_ask.assert_not_called()
        sync_do.assert_not_called()

    def test_gate_stays_the_blocking_sync_seam(self):
        """gate_cmd rides Ranger.gate (subprocess Popen), not any async
        twin — the loop twin keeps the sync-gate parity."""
        agent = Ranger()
        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: True) as gate, \
             mock.patch.object(Ranger, "check_async") as cond:
            res = run(agent.until_async("goal", gate_cmd="true"))
        assert res["already_green"] is True
        gate.assert_called_once()
        cond.assert_not_called()

    def test_condition_verdict_rides_check_async(self):
        """The agent-verified condition gate moves to check_async —
        the only model call that is allowed to await."""
        agent = Ranger()
        async def _check(condition, **ov):
            assert "x exists" == condition    # the condition, not the goal
            return False
        with mock.patch.object(Ranger, "check_async", side_effect=_check), \
             mock.patch.object(Ranger, "ask_async",
                               side_effect=lambda p, **kw: "step"), \
             mock.patch.object(Ranger, "do_async",
                               side_effect=lambda p, **kw: "done"):
            res = run(agent.until_async("goal", condition="x exists",
                                        max_iter=1))
        assert res["achieved"] is False
        assert res["last_gate"] == {"kind": "condition", "ok": False,
                                    "output": ""}

    def test_budget_exhausted_via_the_async_twin(self):
        """token_budget stops the async loop with the honest flag —
        same ledger charge as the sync twin (law 3)."""
        agent = Ranger()

        async def _do(goal, **ov):
            agent._costs["chars_in"] += 4000     # 1000 est tokens/round
            return "worked"

        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: False), \
             mock.patch.object(Ranger, "ask_async",
                               side_effect=lambda p, **kw: "a step"), \
             mock.patch.object(Ranger, "do_async", side_effect=_do):
            outcome = run(agent.until_async("impossible", max_iter=10,
                                            gate_cmd="pytest",
                                            token_budget=1500))
        # mocked ask_async charges nothing; do charges 1000 est
        # tokens/round → round 1 runs (0 spent), round 2 runs (1000 <
        # 1500), round 3 is refused (2000 >= 1500)
        assert outcome["achieved"] is False
        assert outcome["budget_exhausted"] is True
        assert outcome["iterations"] == 2
        assert len(outcome["steps"]) == 2

    def test_malformed_specs_raise_before_any_work_or_snapshot(self):
        """Law 5 at the shared seam: bad max_iter/token_budget/ov refuse
        BEFORE the pre-verdict and before any pre-loop snapshot."""
        agent = Ranger()
        factory, calls = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory), \
             mock.patch.object(Ranger, "gate") as gate, \
             mock.patch.object(Ranger, "snapshot") as snap:
            with pytest.raises(ValueError, match="token_budget"):
                run(agent.until_async("g", token_budget=0))
            with pytest.raises(ValueError, match="max_iter"):
                run(agent.until_async("g", max_iter=True))
            with pytest.raises(TypeError, match="unknown run option"):
                # even with rollback_on_fail: no phantom snapshot ref
                run(agent.until_async("g", rollback_on_fail=True,
                                      gate_cmd="true", bogus=True))
        gate.assert_not_called()
        snap.assert_not_called()
        assert calls == []

    def test_cancelled_error_maps_to_sync_interrupt_payload(self):
        """asyncio.CancelledError is the async world's Ctrl+C: it must
        surface as the SAME KeyboardInterrupt-with-partial-state note
        the sync loop raises (documented contract of the twins)."""
        agent = Ranger()
        # loop-bound primitives live in `state` and are constructed
        # INSIDE the running loop: Python 3.9 binds an asyncio.Event()
        # to the current loop at CONSTRUCTION time (3.10+ defers to
        # first use), so an outer-scope Event() explodes with
        # "There is no current event loop" once any prior asyncio.run
        # has nulled the thread's loop — construct them in scenario().
        state = {"n": 0}

        async def _ask(prompt, **kw):         # step N on round N
            state["n"] += 1
            return f"step {state['n']}"

        async def _do(goal, **ov):
            if state["n"] > 1:                # round 2 parks forever
                state["entered"].set()
                await state["never"].wait()
            return "did"

        async def scenario():
            state["entered"] = asyncio.Event()
            state["never"] = asyncio.Event()
            task = asyncio.ensure_future(agent.until_async(
                "goal", max_iter=3, gate_cmd="x"))
            await state["entered"].wait()    # round 2's do() parked
            task.cancel()
            await task

        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: False), \
             mock.patch.object(Ranger, "ask_async", side_effect=_ask), \
             mock.patch.object(Ranger, "do_async", side_effect=_do):
            with pytest.raises(KeyboardInterrupt) as ei:
                run(scenario())
        msg = str(ei.value)
        assert "until() cancelled" in msg
        assert "nothing claimed complete" in msg
        assert "step 1" in msg                # paid-for progress survives
        assert "achieved" in msg

    def test_twins_are_true_coroutines(self):
        assert inspect.iscoroutinefunction(Ranger.until_async)
        assert inspect.iscoroutinefunction(Ranger.resolve_async)


class TestResolveAsyncTwin:
    def test_result_dicts_match_sync_for_every_status(self):
        agent = Ranger()
        sync_agent = Ranger()
        red = iter([False, False])

        def _gate(cmd, **kw):
            return next(red)

        with mock.patch.object(Ranger, "gate", side_effect=_gate), \
             mock.patch.object(Ranger, "do",
                               side_effect=lambda g, **ov: "nope"), \
             mock.patch.object(Ranger, "plan",
                               side_effect=lambda g, **ov: "1. plan step"):
            sync_res = sync_agent.resolve("cover parse()", max_iter=1,
                                          gate_cmd="pytest")
        red = iter([False, False])

        async def _do(goal, **ov):
            return "nope"

        with mock.patch.object(Ranger, "gate", side_effect=_gate), \
             mock.patch.object(Ranger, "do_async", side_effect=_do), \
             mock.patch.object(Ranger, "_run_async",
                               return_value="1. plan step") as plan_run:
            async_res = run(agent.resolve_async("cover parse()",
                                                max_iter=1,
                                                gate_cmd="pytest"))
        # the plan rode the async transport with the same frozen prompt
        plan_argv_prompt = plan_run.await_args.args[0]
        assert plan_argv_prompt.startswith("Produce an implementation plan")
        assert async_res == sync_res == {
            "status": "FAILED", "goal": "cover parse()",
            "plan": "1. plan step", "iterations": 1, "report": "nope",
            "last_gate": {"kind": "gate_cmd", "ok": False, "output": ""}}
        assert set(async_res) == {"status", "goal", "plan", "iterations",
                                  "report", "last_gate"}
        assert "budget_exhausted" not in async_res

    def test_loop_economics_plan_once_do_once_gate_per_round(self):
        agent = Ranger()
        with mock.patch.object(Ranger, "gate",
                               side_effect=[False, False, True]) as gate, \
             mock.patch.object(Ranger, "do_async",
                               side_effect=lambda g, **ov: "worked") as do, \
             mock.patch.object(Ranger, "_run_async",
                               return_value="plan") as plan_run:
            res = run(agent.resolve_async("goal", max_iter=3,
                                          gate_cmd="pytest"))
        assert res["status"] == "PASS" and res["iterations"] == 2
        assert plan_run.await_count == 1    # plan ONCE, then rounds
        assert do.await_count == 2           # one do per round
        assert gate.call_count == 3          # pre-check + one verdict/round

    def test_zero_round_budget_fails_before_the_plan_call(self):
        agent = Ranger()
        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: False) as gate, \
             mock.patch.object(Ranger, "_run_async") as plan_run:
            res = run(agent.resolve_async("goal", max_iter=0,
                                          gate_cmd="pytest"))
        assert res == {"status": "FAILED", "goal": "goal", "plan": "",
                       "iterations": 0, "report": "",
                       "last_gate": {"kind": "gate_cmd", "ok": False,
                                     "output": ""}}
        plan_run.assert_not_awaited()        # nothing spent beyond pre-verdict

    def test_budget_exhausted_via_the_async_twin(self):
        agent = Ranger()

        async def _do(goal, **ov):
            agent._costs["chars_in"] += 4000
            return "did"

        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: False), \
             mock.patch.object(Ranger, "do_async", side_effect=_do), \
             mock.patch.object(Ranger, "_run_async", return_value="p"):
            outcome = run(agent.resolve_async("impossible", max_iter=10,
                                              gate_cmd="pytest",
                                              token_budget=1500))
        assert outcome["status"] == "FAILED"
        assert outcome["budget_exhausted"] is True
        assert outcome["iterations"] == 2   # 1000/round: 0, then 1000 < 1500

    def test_malformed_specs_raise_before_any_work_or_snapshot(self):
        agent = Ranger()
        factory, calls = make_exec_factory()
        with mock.patch(SPAWN, side_effect=factory), \
             mock.patch.object(Ranger, "gate") as gate, \
             mock.patch.object(Ranger, "snapshot") as snap:
            with pytest.raises(ValueError, match="token_budget"):
                run(agent.resolve_async("g", token_budget=-1))
            with pytest.raises(ValueError, match="max_iter"):
                run(agent.resolve_async("g", max_iter="3"))
            with pytest.raises(TypeError, match="unknown run option"):
                run(agent.resolve_async("g", rollback_on_fail=True,
                                         gate_cmd="true", bogus=True))
        gate.assert_not_called()
        snap.assert_not_called()
        assert calls == []

    def test_cancelled_error_maps_to_sync_interrupt_payload(self):
        agent = Ranger()
        # same 3.9 rule as the until twin test above: build the
        # loop-bound Event INSIDE the running loop, never outside
        state = {}

        async def _do(goal, **ov):
            state["entered"].set()
            await state["never"].wait()     # park round 1 forever
            return "did"

        async def scenario():
            state["entered"] = asyncio.Event()
            state["never"] = asyncio.Event()
            task = asyncio.ensure_future(agent.resolve_async(
                "goal", max_iter=3, gate_cmd="x"))
            await state["entered"].wait()
            task.cancel()
            await task

        with mock.patch.object(Ranger, "gate",
                               side_effect=lambda c, **kw: False), \
             mock.patch.object(Ranger, "do_async", side_effect=_do), \
             mock.patch.object(Ranger, "_run_async", return_value="the plan"):
            with pytest.raises(KeyboardInterrupt) as ei:
                run(scenario())
        msg = str(ei.value)
        assert "resolve() cancelled" in msg
        assert "nothing claimed complete" in msg
        assert "the plan" in msg             # the plan survives the cancel
        assert "FAILED" in msg


# --------------------------------------------------------------------- #
# costs ledger on the async path (issue #6, shared with the sync path)

# --------------------------------------------------------------------- #
# issue #46: do rails leave the event loop + railed do()s serialize
# per agent — a faked git seam that SLEEPS proves the loop stays free,
# a sequenced porcelain script pins away the baseline cross-talk, and
# a real-git repo pins the whole section against genuine porcelain.

class TestDoRailsOffTheLoopAndSerialized:
    """do_async's rails machinery (the `_guard_do` rev-parse + porcelain
    baseline, `_auto_snapshot`, `_check_do_after`'s delta) runs in a
    worker thread via `asyncio.to_thread` — the identical subprocess
    calls, off the loop — and with rails active the WHOLE section
    (baseline -> run -> post-check) serializes on a per-agent lock."""

    @staticmethod
    def _scripted_git(statuses, calls=None):
        """Blocking `ranger.subprocess.run` double: rev-parse answers
        /repo, `status` pops the scripted -z replies in call order
        (the last repeats if the script runs dry)."""
        def fake(cmd, **kw):
            if calls is not None:
                calls.append(list(cmd))
            if cmd[0] != "git":
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="did it\n", stderr="")
            sub = git_sub(cmd)
            if sub == "rev-parse":
                reply = "/repo\n"
            else:
                reply = statuses.pop(0) if statuses else ""
            return subprocess.CompletedProcess(cmd, 0, stdout=reply,
                                               stderr="")
        return fake

    def test_concurrent_ask_not_blocked_while_do_rails_sleep(self):
        """A railed do's git I/O sleeps in the rails thread; a sibling
        ask item must reach its own spawn and answer WITHOUT waiting
        for a single blocking git call to return."""
        agent = Ranger(model="m", cwd="/repo", allow=["src/**"])
        rails_entered = threading.Event()
        windows = []          # (start, end) monotonic per git call

        def sleepy_git(cmd, **kw):
            if cmd[0] != "git":
                return subprocess.CompletedProcess(cmd, 0, stdout="",
                                                    stderr="")
            t0 = time.monotonic()
            rails_entered.set()
            time.sleep(0.3)                      # the loop-blocking villain
            windows.append((t0, time.monotonic()))
            sub = git_sub(cmd)
            reply = "/repo\n" if sub == "rev-parse" else ""
            return subprocess.CompletedProcess(cmd, 0, stdout=reply,
                                               stderr="")

        async def harness(*cmd, **kw):
            if "railed goal" in cmd[-1]:
                return FakeProc(stdout=b"did the railed work")
            return FakeProc(stdout=b"a quick sibling answer")

        async def scenario():
            do_task = asyncio.ensure_future(
                agent.do_async("railed goal"))
            while not rails_entered.is_set():
                await asyncio.sleep(0.01)     # let the rails thread engage
            answer = await agent.ask_async("quick sibling")
            answer_done = time.monotonic()
            report = await do_task
            return answer, answer_done, report

        with mock.patch(SPAWN, side_effect=harness), \
             mock.patch(f"{RANGER_MOD}.run", side_effect=sleepy_git):
            answer, answer_done, report = run(scenario())
        assert answer == "a quick sibling answer"
        assert report == "did the railed work"
        # the ask finished WHILE the first rails git call was still
        # asleep — the loop was never held hostage by the seam
        assert windows and answer_done < windows[0][1]
        assert len(windows) == 3   # rev-parse + baseline + post-check

    def test_concurrent_railed_dos_serialize_no_false_violation(self):
        """The cross-talk repro, pinned: do#1 (slow, in-rails) is
        mid-flight when a sibling railed do#2 runs whose round leaves
        an out-of-rails path. Under per-agent serialization do#1's
        post-check never sees do#2's mutation — it completes clean —
        and do#2 gets the honest violation naming its own path."""
        agent = Ranger(model="m", cwd="/repo", allow=["src/**"])
        statuses = ["", "", "", "?? stray.txt\x00"]

        async def harness(*cmd, **kw):
            # rogue-first dispatch: memory recall embeds the EARLIER
            # exchange (including "slow safe goal") into the rogue's
            # prompt, but never the other way around
            if "rogue goal" in cmd[-1]:
                return FakeProc(stdout=b"did the rogue work")
            await asyncio.sleep(0.2)          # do#1 stays mid-flight
            return FakeProc(stdout=b"did the slow work")

        async def scenario():
            return await asyncio.gather(
                agent.do_async("slow safe goal"),
                agent.do_async("rogue goal"),
                return_exceptions=True)

        with mock.patch(SPAWN, side_effect=harness), \
             mock.patch(f"{RANGER_MOD}.run",
                        side_effect=self._scripted_git(statuses)):
            slow, rogue = run(scenario())
        assert slow == "did the slow work"    # NO false rail violation
        assert isinstance(rogue, RangerError)
        assert "stray.txt" in str(rogue)
        assert "outside the safety rails" in str(rogue)

    def test_with_config_clone_queues_on_the_same_rails_lock(self):
        """A configured variant IS the same agent for rails purposes:
        its railed do sections serialize with the original's, or the
        clone would be a cross-talk escape hatch."""
        agent = Ranger(model="m", cwd="/repo", allow=["src/**"])
        clone = agent.with_config(timeout=30)
        statuses = ["", "", "", "?? stray.txt\x00"]

        async def harness(*cmd, **kw):
            if "rogue goal" in cmd[-1]:   # rogue-first (see the note above)
                return FakeProc(stdout=b"did the rogue work")
            await asyncio.sleep(0.2)
            return FakeProc(stdout=b"did the slow work")

        async def scenario():
            return await asyncio.gather(
                agent.do_async("slow safe goal"),
                clone.do_async("rogue goal"),
                return_exceptions=True)

        with mock.patch(SPAWN, side_effect=harness), \
             mock.patch(f"{RANGER_MOD}.run",
                        side_effect=self._scripted_git(statuses)):
            slow, rogue = run(scenario())
        assert slow == "did the slow work"
        assert isinstance(rogue, RangerError)
        assert "stray.txt" in str(rogue)

    def test_cancelling_par_map_during_rails_is_prompt(self):
        """Cancelling the par_map awaitable while a rails git call is
        (sleeping) in flight must arrive at the next await — not after
        the blocking subprocess returns. Fully mocked seam."""
        agent = Ranger(model="m", cwd="/repo", allow=["src/**"])
        rails_entered = threading.Event()
        times = {}

        def slow_git(cmd, **kw):
            if cmd[0] != "git":
                return subprocess.CompletedProcess(cmd, 0, stdout="",
                                                    stderr="")
            rails_entered.set()
            time.sleep(0.5)                       # would-be 60s hang, shrunk
            times["git_end"] = time.monotonic()
            sub = git_sub(cmd)
            reply = "/repo\n" if sub == "rev-parse" else ""
            return subprocess.CompletedProcess(cmd, 0, stdout=reply,
                                               stderr="")

        async def harness(*cmd, **kw):            # pragma: no cover
            return FakeProc(stdout=b"never reached")

        async def scenario():
            task = asyncio.ensure_future(agent.par_map(
                [{"method": "do", "args": ["railed goal"]}],
                max_concurrency=1))
            while not rails_entered.is_set():
                await asyncio.sleep(0.01)
            times["cancel"] = time.monotonic()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            times["cancelled"] = time.monotonic()

        with mock.patch(SPAWN, side_effect=harness), \
             mock.patch(f"{RANGER_MOD}.run", side_effect=slow_git):
            run(scenario())
        assert times["cancelled"] < times["git_end"]
        assert times["cancelled"] - times["cancel"] < 0.25

    def test_solo_railed_do_async_git_sequence_matches_sync(self):
        """Solo byte-identity: same rails, same scripted git replies and
        the same harness answer — the twin's rails helper call ORDER and
        argv equal the sync path's, and the report is the same."""
        sync_agent = Ranger(model="m", cwd="/repo", allow=["src/**"])
        async_agent = Ranger(model="m", cwd="/repo", allow=["src/**"])
        sync_calls, async_calls = [], []
        harness_reply = FakePopen(stdout="did it\n")

        with mock.patch(f"{RANGER_MOD}.run",
                        side_effect=self._scripted_git(
                            ["", " M src/ok.py\x00"], sync_calls)), \
             mock.patch("ranger._engine._Popen",
                        return_value=harness_reply):
            sync_report = sync_agent.do("goal")

        async def harness(*cmd, **kw):
            return FakeProc(stdout=b"did it\n")

        with mock.patch(SPAWN, side_effect=harness), \
             mock.patch(f"{RANGER_MOD}.run",
                        side_effect=self._scripted_git(
                            ["", " M src/ok.py\x00"], async_calls)):
            async_report = run(async_agent.do_async("goal"))
        assert sync_report == async_report == "did it"
        assert sync_calls == async_calls   # same git argv, same order

    def test_railed_do_async_rebuilds_its_lock_for_a_second_loop(self):
        """Python 3.9 binds asyncio prims to the loop current at
        CONSTRUCTION time (the #19 CI rule): the SAME Ranger railed-
        do_async'd under TWO asyncio.run() loops must rebuild its
        rails lock per loop — never inherit one bound to a dead loop."""
        agent = Ranger(model="m", cwd="/repo", deny=["**/secrets*"])
        loops = []

        async def harness(*cmd, **kw):
            return FakeProc(stdout=b"did it\n")

        for _ in range(2):
            with mock.patch(SPAWN, side_effect=harness), \
                 mock.patch(f"{RANGER_MOD}.run",
                            side_effect=self._scripted_git(["", ""])):
                assert run(agent.do_async("railed goal")) == "did it"
            loops.append(agent._rails_state["loop"])
        assert loops[0] is not None and loops[0] is not loops[1]


class TestRealGitRailedDoSerialization:
    """The #46 section pinned against REAL git porcelain (the
    test_safety.py live-git pattern): a throwaway repo, only the
    harness spawn faked — the rogue round writes the out-of-rails
    path on disk, and the serialization keeps it out of the slow
    sibling's baseline/delta pair."""

    def _repo(self) -> str:
        path = tempfile.mkdtemp(prefix="ranger-issue46-")

        def git(*args):
            subprocess.run(["git", "-C", path, *args], check=True,
                           capture_output=True)
        git("init", "-q")
        (Path(path) / "tracked.txt").write_text("committed\n")
        git("add", "-A", "--")
        git("-c", "user.email=t@example.com", "-c", "user.name=T",
            "commit", "-q", "-m", "seed")
        return path

    def test_concurrent_railed_dos_no_false_violation_real_git(self):
        repo = self._repo()
        try:
            agent = Ranger(cwd=repo, model="m", allow=["src/**"])

            async def harness(*cmd, **kw):
                if "rogue goal" in cmd[-1]:
                    # rogue-first: do#2's round really writes outside src/**
                    (Path(repo) / "stray.txt").write_text("rogue\n")
                    return FakeProc(stdout=b"did the rogue work")
                await asyncio.sleep(0.2)  # do#1 stays mid-flight
                return FakeProc(stdout=b"did the slow work")

            async def scenario():
                return await asyncio.gather(
                    agent.do_async("slow safe goal"),
                    agent.do_async("rogue goal"),
                    return_exceptions=True)

            with mock.patch(SPAWN, side_effect=harness):
                slow, rogue = run(scenario())
            assert slow == "did the slow work"
            assert isinstance(rogue, RangerError)
            assert "stray.txt" in str(rogue)
            assert (Path(repo) / "stray.txt").is_file()  # LEFT MUTATED
        finally:
            shutil.rmtree(repo, ignore_errors=True)


class TestAsyncCostsLedger:

    def test_ask_async_records_into_the_ledger(self):
        agent = Ranger(model="m", cwd=".", memory=False)
        factory, _ = make_exec_factory(stdout=b"hi\n")
        with mock.patch(SPAWN, side_effect=factory):
            assert run(agent.ask_async("hello")) == "hi"
        c = agent.costs
        assert c["calls"] == 1
        assert c["chars_out"] == 2
        assert c["chars_in"] > 0
        assert c["tokens_in"] is None       # no backend telemetry in this mode

    def test_failures_and_cancellations_record_nothing(self):
        agent = Ranger(model="m", cwd=".", memory=False)
        factory, _ = make_exec_factory(stderr=b"boom", returncode=3)
        with mock.patch(SPAWN, side_effect=factory):
            with pytest.raises(RangerHarnessError):
                run(agent.ask_async("q"))
        assert agent.costs == {"calls": 0, "chars_in": 0, "chars_out": 0,
                               "tokens_in": None, "tokens_out": None,
                               "wall_s": 0.0}
