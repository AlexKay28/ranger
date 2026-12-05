"""Issue #18: the opt-in run_log audit trail.

One honest JSONL record per COMPLETED run — agent runs on BOTH
transports (so every until() round records itself) plus every completed
gate() evaluation. Off by default with zero filesystem effects; a bad
value refuses at the shared options seam; a missing parent directory
refuses at the first append (ranger never creates it). All subprocess
calls are mocked — no CLIs, no real git, no live agent runs; every
test here is filesystem-isolated under pytest's tmp_path and safe on
a CI runner with GIT_CONFIG_GLOBAL=/dev/null.
"""

import asyncio
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from unittest import mock

import pytest

from ranger import Ranger, RangerError, RangerTimeout

from _fakes import FakePopen

SYNC_SPAWN = "ranger._engine._Popen"
GATE_SPAWN = "ranger.subprocess.Popen"
ASYNC_SPAWN = "asyncio.create_subprocess_exec"


def fake_agent(stdout="ok"):
    return FakePopen(stdout=stdout)


def records(path):
    """Parse the audit log into record dicts, one per JSONL line."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def gate_proc(rc, out=""):
    """Mock finished shell proc for the gate() subprocess seam."""
    p = mock.Mock()
    p.pid = 99
    p.returncode = rc
    p.communicate = mock.Mock(return_value=(out, ""))
    return p


class TestOffByDefault:
    """No run_log anywhere → zero behavior change, zero filesystem
    effects — nothing opened, created or written anywhere (issue #18:
    the audit log must be opt-in, never ambient)."""

    def test_class_default_is_none(self):
        assert Ranger.run_log is None
        assert Ranger().run_log is None

    def test_runs_and_gates_create_no_files_anywhere(self, tmp_path):
        """Mocked ask + a full until() round with real gate plumbing,
        all with an isolated cwd — and the tree stays empty."""
        agent = Ranger(cwd=str(tmp_path))
        gates = iter([gate_proc(1, "nope"), gate_proc(0, "all good")])
        outs = [fake_agent("hello there"), fake_agent("step"), fake_agent("r1")]
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            agent.ask("hello")
            res = agent.until("goal", gate_cmd="some gate", max_iter=1)
        assert res["achieved"] is True
        assert list(tmp_path.rglob("*")) == [], (
            "no run_log option — nothing may be created anywhere")

    def test_gate_off_creates_no_files(self, tmp_path):
        agent = Ranger(cwd=str(tmp_path))
        with mock.patch(GATE_SPAWN, return_value=gate_proc(0, "fine")):
            assert agent.gate("true") is True
        assert list(tmp_path.rglob("*")) == []


class TestOneRecordPerRun:
    def test_completed_run_appends_one_honest_record(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".", memory=False).with_config(run_log=str(log))
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("hello back")):
            assert agent.ask("hi") == "hello back"
        recs = records(log)
        assert len(recs) == 1
        r = recs[0]
        assert datetime.fromisoformat(r["ts"]) \
            > datetime(1900, 1, 1, tzinfo=timezone.utc)
        assert r["ts"].endswith("+00:00")        # honest: UTC
        assert r["label"] == "ask"
        assert r["backend"] == "opencode"
        assert r["model"]
        assert r["status"] == "ok"
        assert "error" not in r
        assert "last_gate" not in r            # no gate ever ran
        # the costs delta of exactly this run: one call, chars_in equal
        # to the rendered prompt the backend actually received
        assert r["costs_delta"]["calls"] == 1
        assert r["costs_delta"]["chars_in"] == r["prompt_chars"]
        assert r["costs_delta"]["tokens_in"] is None

    def test_prompt_digest_matches_sha256_prefix(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".", memory=False).with_config(run_log=str(log))
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("ok")):
            agent.ask("exact request")
        r = records(log)[0]
        # memory=False + no skills/grants → the rendered prompt IS the
        # request, so the recorded digest is mechanically checkable
        expect = hashlib.sha256(b"exact request").hexdigest()[:16]
        assert r["prompt_sha"] == expect
        assert len(r["prompt_sha"]) == 16

    def test_prompt_text_never_leaks_into_the_log(self, tmp_path):
        secret = "TOPSECRET-CUSTOMER-TRANSCRIPT"
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".", memory=False).with_config(run_log=str(log))
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("ok")):
            agent.ask(f"act on {secret}: the full text follows")
        r = records(log)[0]
        assert r["status"] == "ok"             # the record is there ...
        assert secret not in log.read_text()   # ... and the text is not
        assert secret not in json.dumps(r)

    def test_digest_tracks_rendered_prompt_not_request(self, tmp_path):
        """The digest covers the RENDERED prompt (recall rides along),
        so two identical requests with different history differ — and
        the digest therefore cannot be a hash of the bare request."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=".", memory=True).with_config(run_log=str(log))
        with mock.patch(SYNC_SPAWN,
                        side_effect=[fake_agent("first answer line"),
                                     fake_agent("second")]):
            agent.ask("same request text")
            agent.ask("same request text")
        recs = records(log)
        assert recs[0]["prompt_sha"] != recs[1]["prompt_sha"]
        assert recs[1]["prompt_chars"] > recs[0]["prompt_chars"]

    def test_errors_record_the_error_class_and_zero_delta(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".", timeout=5, retries=0) \
            .with_config(run_log=str(log))
        boom = subprocess.TimeoutExpired(cmd="x", timeout=5)
        with mock.patch(SYNC_SPAWN, side_effect=boom):
            with pytest.raises(RangerTimeout, match="timed out after 5"):
                agent.ask("hi")
        r = records(log)[0]
        assert r["status"] == "error"
        assert r["error"] == "RangerTimeout"
        assert r["prompt_chars"] > 0           # the refused run is measured
        assert r["costs_delta"]["calls"] == 0
        assert r["costs_delta"]["chars_in"] == 0   # nothing completed

    def test_async_twin_records_through_the_same_seam(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".", memory=False).with_config(run_log=str(log))

        async def fake_exec(*cmd, **kw):
            class P:
                pid = 4242
                returncode = 0

                async def communicate(self):
                    return b"async answer", b""

                async def wait(self):
                    return 0
            return P()

        with mock.patch(ASYNC_SPAWN, new=fake_exec):
            assert asyncio.run(agent.ask_async("hi")) == "async answer"
        r = records(log)[0]
        assert r["label"] == "ask"
        assert r["status"] == "ok"
        assert r["costs_delta"]["calls"] == 1

    def test_interrupt_records_nothing(self, tmp_path):
        """An interrupted run never completed — same honesty as the
        costs ledger: no record, no file."""
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".").with_config(run_log=str(log))
        hung = FakePopen(communicate_exc=KeyboardInterrupt())
        with mock.patch(SYNC_SPAWN, return_value=hung), \
                mock.patch("ranger._engine.os.killpg"):
            with pytest.raises(KeyboardInterrupt):
                agent.ask("hi")
        assert not log.exists()


class TestLoopRoundsAndGates:
    """Each until() round records itself (ask, do) and every completed
    gate evaluation gets its own record — with the loop's last_gate
    riding along on the agent runs that follow a gate."""

    def _one_round_green(self, tmp_path):
        """Run a mocked one-round green until(); return its records.

        Gate sequence: red pre-check, then green final check — the
        classic two-gate, one-round loop shape."""
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".").with_config(run_log=str(log))
        gates = iter([gate_proc(1, "2 failed"), gate_proc(0, "all good")])
        outs = [fake_agent("step: fix the parser"),   # ask() round 1
                fake_agent("fixed the parser")]       # do()  round 1
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            res = agent.until("make tests pass",
                              gate_cmd="python -m pytest -q",
                              max_iter=1)
        assert res["achieved"] is True
        return log, records(log)

    @staticmethod
    def _assert_gate_record(g):
        """A gate row: digested COMMAND (never the text), backend-free,
        zero costs (gates never touch the ledger), verdict carried."""
        assert g["backend"] is None and g["model"] is None
        assert g["prompt_chars"] == len("python -m pytest -q")
        assert g["costs_delta"]["calls"] == 0
        assert "last_gate" not in g

    def test_until_round_and_gate_records(self, tmp_path):
        _, recs = self._one_round_green(tmp_path)
        assert [r["label"] for r in recs] == \
            ["gate", "ask", "do", "gate", "loop"]
        for g in (recs[0], recs[-2]):
            self._assert_gate_record(g)
        assert recs[0]["ok"] is False and recs[0]["status"] == "ok"
        assert recs[-2]["ok"] is True
        assert recs[-2]["prompt_sha"] == hashlib.sha256(
            b"python -m pytest -q").hexdigest()[:16]

    def test_round_agent_runs_carry_gate_verdict_and_costs(self, tmp_path):
        _, recs = self._one_round_green(tmp_path)
        ask_r, do_r = recs[1], recs[2]
        # the round's agent runs carry the loop's gate verdict with them
        assert ask_r["last_gate"] == {"ok": False, "output": "2 failed"}
        assert do_r["last_gate"] == {"ok": False, "output": "2 failed"}
        assert ask_r["costs_delta"]["calls"] == 1
        assert do_r["costs_delta"]["calls"] == 1

    def test_gate_spawn_refusal_records_error_and_raises(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".").with_config(run_log=str(log))
        with mock.patch(GATE_SPAWN, side_effect=FileNotFoundError):
            with pytest.raises(RangerError, match="could not spawn"):
                agent.gate("definitely-not-a-command")
        r = records(log)[0]
        assert r["label"] == "gate"
        assert r["status"] == "error"
        assert r["error"] == "RangerError"

    def test_timeout_gate_is_a_completed_red_evaluation(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".").with_config(run_log=str(log))
        hung = gate_proc(1)
        hung.communicate = mock.Mock(
            side_effect=subprocess.TimeoutExpired(cmd="x", timeout=7))
        with mock.patch(GATE_SPAWN, return_value=hung), \
                mock.patch("ranger._util.os.killpg"):
            assert agent.gate("slow-command", timeout=7) is False
        r = records(log)[0]
        # a red verdict is a COMPLETED evaluation, honestly "ok"
        assert r["status"] == "ok" and r["ok"] is False


class TestValidationAndRefusals:
    def test_bad_values_refuse_at_the_shared_seam(self):
        agent = Ranger(cwd=".")
        with mock.patch(SYNC_SPAWN) as spawn:
            for bad in (42, 3.5, ["x"], {"k": 1}, "", "   ",
                        "None", "null"):
                with pytest.raises(ValueError, match="run_log"):
                    agent.ask("hi", run_log=bad)
            spawn.assert_not_called()

    def test_quote_validates_too(self):
        agent = Ranger(cwd=".")
        with pytest.raises(ValueError, match="run_log"):
            agent.quote("hi", run_log="")

    def test_loop_validates_before_any_snapshot(self):
        agent = Ranger(cwd=".")
        with mock.patch.object(Ranger, "snapshot") as snap:
            with pytest.raises(ValueError, match="run_log"):
                agent.until("goal", gate_cmd="true",
                            rollback_on_fail=True, run_log="None")
        snap.assert_not_called()

    def test_missing_parent_dir_refuses_and_fails_the_run(self, tmp_path):
        log = tmp_path / "missing-dir" / "session.jsonl"
        agent = Ranger(cwd=".").with_config(run_log=str(log))
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("ok")):
            with pytest.raises(RangerError, match="does not exist"):
                agent.ask("hi")
        assert not (tmp_path / "missing-dir").exists(), (
            "ranger must refuse to create the parent directory")

    def test_error_record_never_masks_the_original_error(self, tmp_path):
        """A run failing into a broken run_log: the ORIGINAL error is
        what the caller sees, not an audit-append complaint."""
        log = tmp_path / "missing-dir" / "session.jsonl"
        agent = Ranger(cwd=".", timeout=5, retries=0) \
            .with_config(run_log=str(log))
        boom = subprocess.TimeoutExpired(cmd="x", timeout=5)
        with mock.patch(SYNC_SPAWN, side_effect=boom):
            with pytest.raises(RangerTimeout, match="timed out after 5"):
                agent.ask("hi")

    def test_policies_do_not_leak_between_agents(self, tmp_path):
        log = tmp_path / "session.jsonl"
        base = Ranger(cwd=".", memory=False)
        tracked = base.with_config(run_log=str(log))
        with mock.patch(SYNC_SPAWN,
                        side_effect=[fake_agent(), fake_agent()]):
            base.ask("untracked run")
            tracked.ask("tracked run")
        recs = records(log)
        assert len(recs) == 1
        assert recs[0]["status"] == "ok"

    def test_instance_attribute_is_a_policy_too(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".", memory=False)
        agent.run_log = str(log)
        with mock.patch(SYNC_SPAWN, return_value=fake_agent()):
            agent.ask("hi")
        assert len(records(log)) == 1


class TestPerCallAndAppendSemantics:
    def test_one_record_per_run_across_many_runs(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".", memory=False).with_config(run_log=str(log))
        outs = [fake_agent(str(i)) for i in range(5)]
        with mock.patch(SYNC_SPAWN, side_effect=outs):
            for i in range(5):
                agent.ask(f"question {i}")
        recs = records(log)
        assert len(recs) == 5
        assert all(r["status"] == "ok" for r in recs)
        assert [r["costs_delta"]["calls"] for r in recs] == [1] * 5

    def test_per_call_run_log_beats_off_policy(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=".", memory=False)
        assert agent.run_log is None
        with mock.patch(SYNC_SPAWN,
                        side_effect=[fake_agent(), fake_agent()]):
            agent.ask("not logged")
            agent.ask("logged", run_log=str(log))
        recs = records(log)
        assert len(recs) == 1
        # memory=False → the rendered prompt IS the request, digestable
        assert recs[0]["prompt_sha"] == hashlib.sha256(
            b"logged").hexdigest()[:16]
