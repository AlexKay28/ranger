"""Issue #75: the run_log hash chain — `prev` digests + verify_chain.

The audit log's rows were unlinked: append-only by convention only, so
a deleted, reordered or edited row was undetectable. Every record now
carries `prev` — sha256 of the previous row's ON-DISK JSON line (bytes
between newlines, exactly as written); the first row digests the FROZEN
`CHAIN_GENESIS` sentinel; `ranger.verify_chain(path)` walks the file and
REPORTS the first broken link, never raising. Purely additive: one new
key per row, no run_log → byte-identical. All subprocess calls mocked;
every test is filesystem-isolated under pytest's tmp_path.

Frozen-recipe honesty (defended in `ranger._runlog._line_digest`): a row
digest is sha256 over the line bytes EXCLUDING the trailing newline, and
the writer serializes with the one frozen recipe `json.dumps(record,
ensure_ascii=False)`. Any change to either — or to the genesis literal —
changes every chain and reddens the freeze tests here.
"""

import hashlib
import json
import os
from subprocess import TimeoutExpired
from unittest import mock

import pytest

import ranger
from ranger import Ranger, RangerError, RangerTimeout, verify_chain
from ranger._runlog import (CHAIN_GENESIS, _line_digest, append_run_log,
                            append_run_log_best_effort,
                            read_effect_records)

from _fakes import FakePopen

SYNC_SPAWN = "ranger._engine._Popen"
ORIGINAL = "x = 1\n"
EDITED = "x = 1  # fixed\n"
GENESIS_LITERAL = b"ranger.runlog.genesis.v1"   # pinned literally


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    """No wall clock: the retried edit's death is transport-classified,
    so the fixed #60/#72 backoff would really sleep 2.0 s — pin the
    pause twins to no-ops, like test_idempotent's fixture."""
    monkeypatch.setattr("ranger._engine._capacity_pause",
                        lambda exc, attempt: None)

    async def _pause_async(exc, attempt):
        return None
    monkeypatch.setattr("ranger._engine._capacity_pause_async",
                        _pause_async)


def records(path):
    """Parse the audit log into record dicts, one per JSONL line."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def raw_lines(path):
    """The log's on-disk line BYTES, excluding newlines — the exact
    bytes the frozen digest recipe hashes."""
    return [ln for ln in path.read_bytes().split(b"\n") if ln.strip()]


def ask_run(agent, question="hi", stdout="ok"):
    with mock.patch(SYNC_SPAWN, return_value=FakePopen(stdout=stdout)):
        return agent.ask(question)


def tapped(tmp_path):
    """An agent with run_log on — three completed (mocked) runs on it."""
    log = tmp_path / "session.jsonl"
    agent = Ranger(cwd=str(tmp_path), memory=False) \
        .with_config(run_log=str(log))
    for i in range(3):
        ask_run(agent, f"question {i}")
    return agent, log


class TestWriterChains:
    """The append seams stamp `prev` from the file's tail at write
    time — one chain field per row, nothing else changes."""

    def test_first_row_digests_the_frozen_genesis_sentinel(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path), memory=False) \
            .with_config(run_log=str(log))
        ask_run(agent)
        # FROZEN: sha256 of the documented literal — any change to it
        # breaks every chain ever written, so the test pins the bytes
        assert CHAIN_GENESIS == hashlib.sha256(GENESIS_LITERAL).hexdigest()
        assert records(log)[0]["prev"] == CHAIN_GENESIS

    def test_each_row_carries_its_predecessors_digest(self, tmp_path):
        _, log = tapped(tmp_path)
        recs, lines = records(log), raw_lines(log)
        assert len(recs) == 3
        # row i's prev is sha256 of row i-1's ON-DISK line, exactly as
        # written (raw bytes, newline excluded) — recomputed here with
        # plain hashlib, one independent recipe
        for i in (1, 2):
            expect = hashlib.sha256(lines[i - 1]).hexdigest()
            assert recs[i]["prev"] == expect

    def test_prev_is_the_only_key_delta_on_a_pure_label(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path), memory=False) \
            .with_config(run_log=str(log))
        ask_run(agent)
        assert set(records(log)[0]) == {
            "ts", "label", "backend", "model", "prompt_chars",
            "prompt_sha", "status", "costs_delta", "prev"}

    def test_verify_chain_is_exported_caller_tooling(self):
        assert ranger.verify_chain is verify_chain
        assert "verify_chain" in ranger.__all__


class TestVerifyChainOk:
    def test_consecutive_appends_verify_ok_with_exact_row_count(self,
                                                                 tmp_path):
        _, log = tapped(tmp_path)
        assert verify_chain(log) == {"ok": True, "rows": 3, "broken_at": None}

    def test_interspersed_best_effort_and_strict_rows_verify_ok(self,
                                                                tmp_path):
        # writer paths mix: strict completion + best-effort records all
        # chain through the same tail-read
        log = tmp_path / "s.jsonl"
        append_run_log(log, {"ts": "a", "label": "ask", "status": "ok"})
        append_run_log_best_effort(
            log, {"ts": "b", "label": "ask", "status": "error",
                  "error": "RangerTimeout"})
        append_run_log(log, {"ts": "c", "label": "gate", "status": "ok"})
        assert verify_chain(log) == {"ok": True, "rows": 3, "broken_at": None}

    def test_missing_file_is_zero_rows_ok(self, tmp_path):
        # absence of evidence is not evidence of tampering — verify
        # reports what the file IS, and a deleted log is beyond any
        # in-file chain's sight (the documented limit)
        assert verify_chain(tmp_path / "never-there.jsonl") == \
            {"ok": True, "rows": 0, "broken_at": None}

    def test_empty_and_blank_only_files_are_zero_rows_ok(self, tmp_path):
        empty = tmp_path / "empty.jsonl"
        empty.write_bytes(b"")
        assert verify_chain(empty) == {"ok": True, "rows": 0,
                                      "broken_at": None}
        blank = tmp_path / "blank.jsonl"
        blank.write_bytes(b"\n\n  \n")
        assert verify_chain(blank) == {"ok": True, "rows": 0,
                                      "broken_at": None}


class TestVerifyChainDetectsTamper:
    """Tamper evidence is a mechanical report: the first row that does
    not link onto its predecessor, at its exact index — never a raise."""

    def _rewrite(self, path, lines):
        path.write_bytes(b"\n".join(lines) + b"\n")

    def test_deleted_middle_row_breaks_at_exact_index(self, tmp_path):
        _, log = tapped(tmp_path)
        lines = raw_lines(log)
        self._rewrite(log, [lines[0], lines[2]])    # row 1 deleted
        # the survivor after the gap is the first provable break: its
        # prev names a row that no longer precedes it
        v = verify_chain(log)
        assert v == {"ok": False, "rows": 2, "broken_at": 1}

    def test_deleted_first_row_breaks_at_index_zero(self, tmp_path):
        _, log = tapped(tmp_path)
        lines = raw_lines(log)
        self._rewrite(log, lines[1:])
        v = verify_chain(log)
        assert v == {"ok": False, "rows": 2, "broken_at": 0}

    def test_edited_row_text_is_detected_by_the_next_link(self, tmp_path):
        _, log = tapped(tmp_path)
        lines = raw_lines(log)
        edited = lines[1].replace(b'"label": "ask"', b'"label": "do"')
        self._rewrite(log, [lines[0], edited, lines[2]])
        # the edit lives IN row 1; row 2's prev proves it — the first
        # broken link, reported at the row that carries the proof
        assert verify_chain(log) == {"ok": False, "rows": 3, "broken_at": 2}

    def test_forged_prev_field_is_detected_at_the_row_itself(self, tmp_path):
        _, log = tapped(tmp_path)
        lines = raw_lines(log)
        rec = json.loads(lines[1])
        rec["prev"] = CHAIN_GENESIS           # re-chained onto genesis
        forged = json.dumps(rec, ensure_ascii=False).encode()
        self._rewrite(log, [lines[0], forged, lines[2]])
        assert verify_chain(log)["broken_at"] == 1

    def test_row_without_prev_is_detected(self, tmp_path):
        _, log = tapped(tmp_path)
        lines = raw_lines(log)
        rec = json.loads(lines[1])
        rec.pop("prev")
        stripped = json.dumps(rec, ensure_ascii=False).encode()
        self._rewrite(log, [lines[0], stripped, lines[2]])
        assert verify_chain(log)["broken_at"] == 1

    def test_reordered_rows_are_detected(self, tmp_path):
        _, log = tapped(tmp_path)
        lines = raw_lines(log)
        self._rewrite(log, [lines[0], lines[2], lines[1]])
        v = verify_chain(log)
        assert v["ok"] is False
        assert v["broken_at"] == 1

    def test_truncated_line_is_reported_never_raised(self, tmp_path):
        _, log = tapped(tmp_path)
        lines = raw_lines(log)
        torn = lines[0][:20]                  # a crashed outside writer
        self._rewrite(log, [torn, lines[1], lines[2]])
        assert verify_chain(log) == {"ok": False, "rows": 3, "broken_at": 0}

    def test_last_row_tamper_is_the_documented_prev_only_limit(self,
                                                               tmp_path):
        """Honest boundary, pinned: the chain proves each row against
        its SUCCESSOR, so the final row (no successor in the file) is
        outside prev-only evidence — documented in verify_chain, never
        overclaimed."""
        _, log = tapped(tmp_path)
        lines = raw_lines(log)
        edited = lines[2].replace(b'"question 2"', b'"question 9"')
        self._rewrite(log, [lines[0], lines[1], edited])
        assert verify_chain(log) == {"ok": True, "rows": 3, "broken_at": None}


class TestBestEffortParticipation:
    """#74's best-effort records (retry/error) ride the SAME chain:
    a failed best-effort append leaves the on-disk tail untouched, and
    the next strict append re-reads it — no silent permanent gap."""

    def _agent(self, tmp_path, **extra):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path), memory=False) \
            .with_config(run_log=str(log), **extra)
        return agent, log

    def test_retry_and_already_applied_records_chain_correctly(self,
                                                               tmp_path):
        agent, log = self._agent(tmp_path, retries=1,
                                 idempotent_effectful=True)
        f = tmp_path / "f.py"
        f.write_text(ORIGINAL, encoding="utf-8")

        def die_after_write(*args, **kwargs):
            f.write_text(EDITED, encoding="utf-8")
            return FakePopen(stdout="", stderr="connection reset by peer",
                             returncode=1)
        with mock.patch(SYNC_SPAWN, side_effect=die_after_write):
            report = agent.edit(f, "fix the bug")
        assert report.startswith("[ranger already-applied]")
        recs = records(log)
        assert [r["status"] for r in recs] == ["retry", "ok"]
        # the best-effort "retry" record and the strict already-applied
        # completion form ONE intact chain
        assert verify_chain(log) == {"ok": True, "rows": 2, "broken_at": None}

    def test_failed_best_effort_append_leaves_no_permanent_gap(self,
                                                               tmp_path):
        agent, log = self._agent(tmp_path, retries=0, timeout=5)
        ask_run(agent, "fine")                # row 0 lands, fsync real

        # the errored run's best-effort record dies BEFORE the write;
        # the original RangerTimeout keeps traveling (best-effort
        # swallows the log failure — the run's error is what matters)
        real_open, seen = open, []

        def flaky_open(file, mode="r", *args, **kwargs):
            if mode == "a" and not seen:
                seen.append(1)
                raise OSError("disk full")
            return real_open(file, mode, *args, **kwargs)
        with mock.patch("ranger._runlog.open", side_effect=flaky_open):
            with mock.patch(SYNC_SPAWN,
                            side_effect=TimeoutExpired(cmd="x", timeout=5)):
                with pytest.raises(RangerTimeout, match="timed out after 5"):
                    agent.ask("boom")
        ask_run(agent, "fine again")          # strict append re-reads tail
        # the error record never landed; the log shows exactly the two
        # completed runs, still one intact chain — the failed
        # best-effort append left no gap to heal and none to hide
        assert verify_chain(log) == {"ok": True, "rows": 2, "broken_at": None}
        assert [r["status"] for r in records(log)] == ["ok", "ok"]

    def test_unreadable_tail_refuses_rather_than_guessed_chain(self):
        # a strict append that cannot READ its predecessor refuses —
        # a guessed prev digest would corrupt the chain silently
        with mock.patch("ranger._runlog.open",
                        side_effect=PermissionError("no read")):
            with pytest.raises(RangerError, match="could not be read"):
                append_run_log("/nonexistent-context/plain.jsonl",
                               {"ts": "a", "label": "ask", "status": "ok"})

    def test_unreadable_file_is_reported_not_raised(self, tmp_path):
        from pathlib import Path
        log = tmp_path / "s.jsonl"
        log.write_bytes(b"{\"prev\": \"x\"}\n")   # exists on disk
        with mock.patch.object(Path, "read_bytes",
                               side_effect=PermissionError("no read")):
            # a broken/failed CHECK, reported as a verdict, never raised
            assert verify_chain(log) == {"ok": False, "rows": 0,
                                         "broken_at": None}


class TestReplayGuardOnChainedLogs:
    """#74's read-back is unaffected by the one new key: the replay
    guard still finds its (label, envelope) records on chained logs."""

    def test_read_effect_records_filters_chained_rows(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path), memory=False) \
            .with_config(run_log=str(log))
        ask_run(agent, "one")
        ask_run(agent, "two")
        recs = read_effect_records(log, "ask", "no-such-envelope")
        assert recs == []                      # filtering unaffected
        rows = records(log)
        assert all("prev" in r for r in rows)
        assert verify_chain(log)["ok"] is True


class TestFrozenRecipe:
    """The digest recipe and the genesis literal are contract — a
    freeze test pins both: change the recipe, these redden."""

    def test_genesis_literal_is_frozen_bytes(self):
        assert CHAIN_GENESIS == \
            hashlib.sha256(b"ranger.runlog.genesis.v1").hexdigest()

    def test_digest_is_sha256_of_the_written_line_bytes(self, tmp_path):
        log = tmp_path / "s.jsonl"
        append_run_log(log, {"ts": "a", "label": "ask", "status": "ok"})
        append_run_log(log, {"ts": "b", "label": "ask", "status": "ok"})
        first, second = raw_lines(log)
        # the library's helper and an independent recomputation agree,
        # and the trailing newline is NOT part of the digested bytes
        digest_with_newline = hashlib.sha256(first + b"\n").hexdigest()
        assert _line_digest(first) == hashlib.sha256(first).hexdigest()
        assert _line_digest(first) != digest_with_newline
        assert json.loads(second)["prev"] == hashlib.sha256(first).hexdigest()

    def test_off_by_default_stays_byte_identical_no_files(self, tmp_path):
        agent = Ranger(cwd=str(tmp_path), memory=False)
        ask_run(agent, "untracked")
        assert list(tmp_path.rglob("*")) == [], (
            "no run_log option — the chain adds nothing either; zero "
            "behavior change with the option unset")
