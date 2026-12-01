"""Issue #74: idempotent_effectful — the run_log-backed replay guard.

Retried write/edit/transform runs were at-least-once: a timeout-class
failure hits exactly the runs most likely to have already done their
work (the child wrote the file, the transport died before the
verdict), and the re-spawn re-applied the side effect. The policy
(opt-in per call / with_config, default False) makes each retry decide
mechanically against the audit log BEFORE re-spawning: already landed
→ honest "[ranger already-applied]" no-op; target externally changed
mid-retry → loud RangerError refusing the double-apply; no evidence →
today's behavior. Without a run_log there is NO protection — honestly
inert, never a sidecar file. All subprocess calls mocked, no wall
time (backoff seams patched where a classified failure would sleep).
"""

import asyncio
import json
from unittest import mock

import pytest

from ranger import Ranger, RangerError
from ranger._contracts import _edit_prompt
from ranger._runlog import digest_prefix, target_digest

from _fakes import FakePopen

SYNC_SPAWN = "ranger._engine._Popen"
ASYNC_SPAWN = "asyncio.create_subprocess_exec"
MARK = "[ranger already-applied]"

ORIGINAL = "x = 1\n"
EDITED = "x = 1  # fixed\n"


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    """No wall clock: the dead transports SAY transport-classified
    things (exercising the classified-infra path), so the fixed
    #60/#72 backoff would really sleep 2.0 s per retry — pin the
    pause twins to no-ops, like test_async's asyncio.sleep patches."""
    monkeypatch.setattr("ranger._engine._capacity_pause",
                        lambda exc, attempt: None)

    async def _pause_async(exc, attempt):
        return None
    monkeypatch.setattr("ranger._engine._capacity_pause_async",
                        _pause_async)


def records(path):
    """Parse the audit log into record dicts, one per JSONL line."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def die_after_write(target, content):
    """Popen factory faking a post-write transport death: the child
    wrote the file, then the CLI exited nonzero before a verdict."""
    def factory(*args, **kwargs):
        target.write_text(content, encoding="utf-8")
        return FakePopen(stdout="", stderr="connection reset by peer",
                         returncode=1)
    return factory


def apply_then_succeed(target, content):
    """Popen factory faking a successful real edit: the child writes
    the (changed) file and returns a clean verdict."""
    def factory(*args, **kwargs):
        target.write_text(content, encoding="utf-8")
        return FakePopen(stdout="done")
    return factory


def scripted(*behaviors):
    """A single Popen factory replaying a scripted attempt sequence —
    mock side_effect LISTS return callables verbatim instead of
    calling them, so the sequence must be driven by one factory."""
    steps = iter(behaviors)

    def factory(*args, **kwargs):
        step = next(steps)
        return step(*args, **kwargs) if callable(step) else step
    return factory


def die_async_after_write(target, content):
    """asyncio.create_subprocess_exec twin of die_after_write."""
    def factory(*cmd, **kwargs):
        target.write_text(content, encoding="utf-8")

        class P:
            pid = 4242
            returncode = 1

            async def communicate(self):
                return b"", b"transport died"

            async def wait(self):
                return 1
        return P()
    return factory


class TestReplayNoop:
    """The primary at-least-once hole, closed: a retried edit whose
    failed attempt already wrote the file no-ops honestly instead of
    re-applying (policy on + run_log on)."""

    def _armed(self, tmp_path, **extra):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log),
                              **extra))
        return agent, log, tmp_path / "f.py"

    def test_edit_retried_after_post_write_death_noops(self, tmp_path):
        agent, log, f = self._armed(tmp_path)
        f.write_text(ORIGINAL, encoding="utf-8")
        with mock.patch(SYNC_SPAWN,
                        side_effect=die_after_write(f, EDITED)) as spawn:
            report = agent.edit(f, "fix the bug")
        # the re-spawn was skipped: ONE harness attempt total, the file
        # carries exactly the single application, and the report is the
        # honest already-applied marker (never a fabricated agent text)
        assert spawn.call_count == 1
        assert report.startswith(MARK)
        assert "edit()" in report
        assert f.read_text(encoding="utf-8") == EDITED
        # the audit trail: one "retry" attempt record (evidence of the
        # failed attempt), then one "ok" record marked already_applied
        recs = records(log)
        assert [r["status"] for r in recs] == ["retry", "ok"]
        assert recs[1]["already_applied"] is True
        assert recs[1]["label"] == "edit"
        # the attempt record's digests are mechanically checkable
        assert recs[0]["before_digest"] == digest_prefix(ORIGINAL)
        assert recs[0]["after_digest"] == digest_prefix(EDITED)
        # per-call budget honesty: the no-op ledger claims no run
        assert recs[1]["costs_delta"]["calls"] == 0

    def test_write_retried_after_post_write_death_noops(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log)))
        out = tmp_path / "report.md"
        with mock.patch(SYNC_SPAWN,
                        side_effect=die_after_write(out, "the answer")) \
                as spawn:
            path = agent.write("write the report", out)
        assert spawn.call_count == 1          # no re-spawn over landed work
        assert path == str(out)
        assert out.read_text(encoding="utf-8") == "the answer"
        # write()'s postcheck confirms the file mechanically, even
        # though no agent answer ever came back
        recs = records(log)
        assert recs[0]["status"] == "retry"
        # a target that did not exist before records the honest
        # absence marker, never a fabricated before-digest
        assert recs[0]["before_digest"] is None
        assert recs[0]["after_digest"] == digest_prefix("the answer")

    def test_transform_fanout_gets_per_file_protection(self, tmp_path):
        # the glob names no single target — protection rides the ONE
        # per-file edit() (its target identity), never the batch
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log)))
        f = tmp_path / "a.py"
        f.write_text(ORIGINAL, encoding="utf-8")
        with mock.patch(SYNC_SPAWN,
                        side_effect=die_after_write(f, EDITED)) as spawn:
            results = agent.transform("*.py", "fix the bug")
        assert spawn.call_count == 1
        assert results[0]["file"].endswith("a.py")
        assert results[0]["report"].startswith(MARK)
        assert "error" not in results[0]
        assert f.read_text(encoding="utf-8") == EDITED

    def test_async_twin_replay_is_identical(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log)))
        f = tmp_path / "f.py"
        f.write_text(ORIGINAL, encoding="utf-8")
        with mock.patch(ASYNC_SPAWN,
                        side_effect=die_async_after_write(f, EDITED)) \
                as spawn:
            report = asyncio.run(agent.edit_async(f, "fix the bug"))
        assert spawn.call_count == 1          # one hook, both ladders
        assert report.startswith(MARK)
        assert f.read_text(encoding="utf-8") == EDITED
        assert [r["status"] for r in records(log)] == ["retry", "ok"]
        assert records(log)[1]["already_applied"] is True


class TestReplayDoubleApplyRefusal:
    """Same envelope, target externally reverted/changed mid-retry: a
    loud RangerError — never a silent re-edit onto changed work."""

    def _reverter(self, path, content):
        # the external mutation must land AFTER the failed attempt's
        # record was written (the store's evidence) and BEFORE the
        # retry decision reads the target — the best-effort record
        # append is the free mock point for exactly that window, and
        # it still writes the REAL record so the log stays honest
        from ranger._runlog import append_run_log_best_effort as real

        def append_then_revert(run_log, record):
            real(run_log, record)
            path.write_text(content, encoding="utf-8")
        return mock.patch("ranger._effect.append_run_log_best_effort",
                          side_effect=append_then_revert)

    def test_edit_target_reverted_mid_retry_refuses_loudly(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log)))
        f = tmp_path / "f.py"
        f.write_text(ORIGINAL, encoding="utf-8")
        with mock.patch(SYNC_SPAWN,
                        side_effect=die_after_write(f, EDITED)) as spawn, \
                self._reverter(f, ORIGINAL):
            with pytest.raises(RangerError, match="double-apply") as exc:
                agent.edit(f, "fix the bug")
        # the refusal quotes the recorded after-digest vs the current one
        assert digest_prefix(EDITED) in str(exc.value)
        assert digest_prefix(ORIGINAL) in str(exc.value)
        assert MARK not in str(exc.value)      # a refusal, not a no-op
        assert spawn.call_count == 1            # and never a re-spawn
        assert f.read_text(encoding="utf-8") == ORIGINAL  # untouched

    def test_write_target_changed_mid_retry_refuses_loudly(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log)))
        out = tmp_path / "r.md"
        with mock.patch(SYNC_SPAWN,
                        side_effect=die_after_write(out, "mine")) as spawn, \
                self._reverter(out, "someone else edit"):
            with pytest.raises(RangerError, match="double-apply"):
                agent.write("write the report", out)
        assert spawn.call_count == 1
        assert out.read_text(encoding="utf-8") == "someone else edit"


class TestUnarmedIsTodaysBehavior:
    """Policy OFF / run_log OFF / no evidence: byte-for-bit today —
    the re-spawn happens exactly as before the policy existed."""

    def test_policy_off_respawns_normally(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(run_log=str(log)))   # policy off
        f = tmp_path / "f.py"
        f.write_text(ORIGINAL, encoding="utf-8")
        with mock.patch(SYNC_SPAWN,
                        side_effect=scripted(
                            die_after_write(f, "half edit"),
                            apply_then_succeed(f, EDITED))) as spawn:
            report = agent.edit(f, "fix the bug")
        assert spawn.call_count == 2          # today's ordinary respawn
        assert report == "done"
        assert MARK not in report
        # records: ONLY the successful run — failed intermediate
        # attempts were invisible before #74, and stay invisible
        recs = records(log)
        assert [r["status"] for r in recs] == ["ok"]
        assert "already_applied" not in recs[0]
        assert recs[0]["before_digest"] == digest_prefix(ORIGINAL)
        assert recs[0]["after_digest"] == digest_prefix(EDITED)

    def test_run_log_off_means_no_protection_and_no_files(self, tmp_path):
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True))  # no run_log
        assert agent.run_log is None
        f = tmp_path / "f.py"
        f.write_text(ORIGINAL, encoding="utf-8")

        def second_attempt(*args, **kwargs):
            return FakePopen(stdout="done")
        with mock.patch(SYNC_SPAWN,
                        side_effect=scripted(
                            die_after_write(f, EDITED),
                            second_attempt)) as spawn:
            report = agent.edit(f, "fix the bug")
        assert spawn.call_count == 2            # the guard is honestly inert
        assert report == "done"
        # no sidecar, no log, nothing created — the policy without a
        # run_log is a documented no-op, never a filesystem effect
        assert [p.name for p in tmp_path.rglob("*.jsonl")] == []


class TestDoIsDocumentedUnprotected:
    """do() names no single target, so the replay guard cannot verify
    a retried round — pinned as honest absence, never faked."""

    def test_do_retry_respawns_and_records_absence_markers(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log)))
        with mock.patch(SYNC_SPAWN,
                        side_effect=[FakePopen(stderr="boom", returncode=1),
                                     FakePopen(stdout="did it")]) as spawn:
            assert agent.do("fix everything") == "did it"
        assert spawn.call_count == 2          # today's behavior, doc'd
        recs = records(log)
        r = recs[-1]
        assert r["label"] == "do" and r["status"] == "ok"
        # the three digest fields exist but carry the honest absence
        # marker — the documented do() limitation, no fake digests
        assert (r["envelope_digest"], r["before_digest"],
                r["after_digest"]) == (None, None, None)
        # every finding in the audit log echoes the doc'd limitation: a
        # failed do attempt never claims applied-or-not


class TestRecordContents:
    """Effectful labels carry the evidence triple; pure labels keep
    today's exact record key set (policy irrelevant — recording rides
    the run_log alone)."""

    def test_edit_record_carries_envelope_and_content_digests(self,
                                                               tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))     # policy OFF: still recorded
        f = tmp_path / "f.py"
        f.write_text(ORIGINAL, encoding="utf-8")
        with mock.patch(SYNC_SPAWN,
                        side_effect=apply_then_succeed(f, EDITED)):
            agent.edit(f, "fix the bug")
        recs = records(log)
        assert len(recs) == 1
        r = recs[0]
        # envelope = the ONE digest machinery over (frozen prompt +
        # resolved target identity) — mechanically recomputable
        expected_envelope = digest_prefix(f"{_edit_prompt(f, 'fix the bug')}"
                                          f"\x00{f}")
        assert r["envelope_digest"] == expected_envelope
        assert r["before_digest"] == digest_prefix(ORIGINAL)
        assert r["after_digest"] == target_digest(f)

    def test_pure_label_records_keep_todays_key_set(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), memory=False)
                 .with_config(idempotent_effectful=True,
                              run_log=str(log)))
        with mock.patch(SYNC_SPAWN, return_value=FakePopen("ok")):
            agent.ask("hi")
        r = records(log)[0]
        # issue #75: the ONE key delta is `prev` (the hash-chain link)
        assert set(r) == {"ts", "label", "backend", "model", "prompt_chars",
                          "prompt_sha", "status", "costs_delta", "prev"}
        assert r["label"] == "ask"

    def test_write_before_digest_absent_for_new_file(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        out = tmp_path / "new.md"
        # dry_run: the read-only plan run writes nothing, so the
        # honest record shows the target ABSENT at both digest moments
        with mock.patch(SYNC_SPAWN, return_value=FakePopen(str(out))):
            agent.write("report", out, dry_run=True)
        r = records(log)[0]
        assert r["label"] == "write"
        assert r["before_digest"] is None      # no file existed — honest
        assert r["after_digest"] is None       # still none — no fake
        assert not out.exists()


class TestSeamValidation:
    """The bool-policy validation shape (like lean_env): a bad value
    refuses EARLY at the shared options seam — before any spawn."""

    def test_bad_values_refuse_at_ask_and_quote_without_spawning(self):
        agent = Ranger(cwd=".")
        with mock.patch(SYNC_SPAWN) as spawn:
            for bad in ("yes", "truthy", 1, 0, [True], {"k": 1}):
                with pytest.raises(ValueError,
                                   match="idempotent_effectful"):
                    agent.ask("hi", idempotent_effectful=bad)
                with pytest.raises(ValueError,
                                   match="idempotent_effectful"):
                    agent.quote("hi", idempotent_effectful=bad)
            spawn.assert_not_called()

    def test_none_and_bools_are_accepted_spellings(self, tmp_path):
        agent = Ranger(cwd=".")
        with mock.patch(SYNC_SPAWN,
                        return_value=FakePopen("ok")) as ok:
            agent.ask("a", idempotent_effectful=None)   # off, like evidence
            agent.ask("b", idempotent_effectful=False)
            agent.ask("c", idempotent_effectful=True)   # armed (no log)
            assert ok.call_count == 3

    def test_default_is_off_and_with_config_carries_the_policy(self):
        assert Ranger.idempotent_effectful is False
        agent = Ranger(cwd=".")
        assert agent.idempotent_effectful is False
        clone = agent.with_config(idempotent_effectful=True)
        assert clone.idempotent_effectful is True
        assert agent.idempotent_effectful is False   # the original is kept
        # per-call value beats the policy, exactly like lean_env
        with mock.patch(SYNC_SPAWN, return_value=FakePopen("ok")):
            assert clone.ask("x", idempotent_effectful=False) == "ok"


class TestRetryDecisionTruthTable:
    """Nothing-landed and no-evidence branches: ordinary respawn."""

    def test_death_before_work_respawns_normally(self, tmp_path):
        # the failed attempt never wrote: recorded after == baseline →
        # the retry re-spawns exactly like today; the second attempt
        # completes the edit
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log)))
        f = tmp_path / "f.py"
        f.write_text(ORIGINAL, encoding="utf-8")

        def first(*args, **kwargs):
            return FakePopen(stderr="died", returncode=1)
        with mock.patch(SYNC_SPAWN,
                        side_effect=scripted(first,
                                            apply_then_succeed(f, EDITED))) \
                as spawn:
            assert agent.edit(f, "fix the bug") == "done"
        assert spawn.call_count == 2

    def test_exhausted_retries_keep_todays_final_error(self, tmp_path):
        log = tmp_path / "session.jsonl"
        agent = (Ranger(cwd=str(tmp_path), retries=1)
                 .with_config(idempotent_effectful=True, run_log=str(log)))
        f = tmp_path / "f.py"
        f.write_text(ORIGINAL, encoding="utf-8")

        def died(*args, **kwargs):
            return FakePopen(stderr="died", returncode=1)
        with mock.patch(SYNC_SPAWN,
                        side_effect=scripted(died, died)) as spawn:
            with pytest.raises(RangerError, match="run failed"):
                agent.edit(f, "fix the bug")
        assert spawn.call_count == 2
        # law 3: exhaustion is never swallowed — one retry attempt
        # record, then the honest final error record
        statuses = [r["status"] for r in records(log)]
        assert statuses == ["retry", "error"]
