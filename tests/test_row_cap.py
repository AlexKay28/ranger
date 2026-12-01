"""Row-size truth (post-0.12.0 review) — the contracts nothing pinned.

Three blind spots the review round exposed, all pinned here with
mocked/deterministic machinery, no wall clock:

1. the `_CHAIN_LOCK` contract: N threads × M strict appends to ONE
   shared log through the public `append_run_log` — the lock is what
   keeps the read-tail + append pair atomic for par_map/async
   completions, and nothing tested it;
2. the row-cap clamp (`_MAX_ROW_BYTES`): an over-cap row REFUSES
   (strict, quoting size and bound) or skips + logs (best-effort,
   re-chain later), the two reachable fat fields (`predicate`,
   `last_gate` output) are clipped with an honest marker, and the
   `_tail_window_lines` growth branch — unreachable for compliant
   rows by construction — still digests a hand-FORGED over-window
   line correctly;
3. the strict loop-outcome sequencing: when the outcome append
   refuses after composition, the RangerError reaches the caller and
   the rollback_on_fail arm's tree restore has ALREADY happened
   (result composed → append refused → side effects honest, law 3).

All subprocess calls mocked; every test is filesystem-isolated
under pytest's tmp_path.
"""

import hashlib
import json
import shutil
import threading
from unittest import mock

import pytest

from ranger import Ranger, RangerError, verify_chain
from ranger._runlog import (_EVIDENCE_CLIP_BYTES, _EVIDENCE_CLIP_MARK,
                            _MAX_ROW_BYTES, _TAIL_WINDOW, append_run_log,
                            append_run_log_best_effort,
                            loop_outcome_record, SHA_PREFIX)
from ranger._util import GATE_OUT_CLIP

from _fakes import FakePopen

SYNC_SPAWN = "ranger._engine._Popen"
GATE_SPAWN = "ranger.subprocess.Popen"

#: the threading-test shape (kept tiny: real fsync per append, no wall
#: clock beyond the barriers and joins)
THREADS = 4
APPENDS = 8

#: the red-budget sequencing pin: the rows on disk when the mocked
#: rollback runs (pre-check gate, round-1 ask, do, round-1 gate)
PRE_RESTORE_ROWS = 4

#: the forged-line test's sizes: a last line far over `_TAIL_WINDOW`,
#: and the row count it leaves whole+appended on the chain
FORGED_PAD = 20000
FORGED_FILE_ROWS = 3

#: row-shaped fat-payload sizes for the cap tests
FAT_ROW_BYTES = 9000
LONG_PREDICATE = 3000


def records(path):
    """Parse the audit log into record dicts, one per JSONL line."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def raw_lines(path):
    """The log's on-disk line BYTES, excluding newlines."""
    return [ln for ln in path.read_bytes().split(b"\n") if ln.strip()]


def sha16(text):
    """The digest family's recipe, recomputed independently (law 5)."""
    return hashlib.sha256(text.encode("utf-8")
                           ).hexdigest()[:SHA_PREFIX]


#: gate() proc mocks share one fixed pid (shape only, like the suite's
#: other gate mocks)
GATE_PID = 99


def gate_proc(rc, out=""):
    """Mock finished shell proc for the gate() subprocess seam."""
    p = mock.Mock()
    p.pid = GATE_PID
    p.returncode = rc
    p.communicate = mock.Mock(return_value=(out, ""))
    return p


def fake_snapshot(tag=None, **kw):
    """Mocked pre-loop snapshot: always arms a tag (shape only)."""
    return {"tag": tag}


def vanishing_rollback(logdir, log, proof):
    """A mocked rollback restoring the tree by sweeping the run_log's
    untracked parent directory away — the reachable composition-time
    refusal of the outcome append. Captures its row count as proof."""
    def rollback(tag=None, **kw):
        proof["rows_at_restore"] = len(raw_lines(log))
        shutil.rmtree(logdir)
        return {"tag": tag, "restored": ["logs"]}
    return rollback


class TestRowCapRefusals:
    """Over-cap rows never land; the refusal quotes size and bound."""

    def test_strict_over_cap_row_refuses_and_quotes_the_bound(self,
                                                              tmp_path):
        """An over-cap strict append refuses BEFORE the open — loud,
        quoting both the actual size and the frozen bound (law 3)."""
        log = tmp_path / "s.jsonl"
        fat = {"ts": "a", "label": "ask", "status": "ok",
               "note": "x" * FAT_ROW_BYTES}
        with pytest.raises(RangerError, match=str(_MAX_ROW_BYTES)) as exc:
            append_run_log(log, fat)
        assert str(len(json.dumps(fat, ensure_ascii=False)
                      .encode("utf-8")) + 1) in str(exc.value), (
            "the refusal must quote the actual row size")
        assert not log.exists(), (
            "a refused row must leave nothing on disk — the check "
            "precedes the open")

    def test_best_effort_over_cap_row_skips_and_rechains(self, tmp_path,
                                                         caplog):
        """The existing best-effort contract, pinned for the new
        refusal: the run/result is never masked, the row never lands,
        and the NEXT strict append re-reads the tail — the recovery
        semantics that keep the refused skip from being a gap."""
        log = tmp_path / "s.jsonl"
        append_run_log(log, {"ts": "a", "label": "ask", "status": "ok"})
        append_run_log(log, {"ts": "b", "label": "ask", "status": "ok"})
        fat = {"ts": "c", "label": "ask", "status": "retry",
               "note": "y" * FAT_ROW_BYTES}
        with caplog.at_level("WARNING"):
            append_run_log_best_effort(log, fat)   # must NOT raise
        assert "could not be written" in caplog.text
        assert str(_MAX_ROW_BYTES) in caplog.text
        assert len(raw_lines(log)) == 2, "the over-cap row never lands"
        append_run_log(log, {"ts": "d", "label": "ask", "status": "ok"})
        # no gap to heal and none to hide: three rows, one chain
        assert verify_chain(log) == {"ok": True, "rows": FORGED_FILE_ROWS,
                                     "broken_at": None}


class TestEvidenceClips:
    """The reachable fat fields clip HONESTLY: marked, digest exact."""

    def test_predicate_over_budget_clips_marked_and_digests_full(self):
        """The clip is marked twice (frozen mark + boolean key) and
        the digest covers the FULL declared text — the caller's
        audit-compare stays exact (the defense of the decision)."""
        rec = loop_outcome_record("until", True, 2, "z" * LONG_PREDICATE)
        assert rec["predicate"].endswith(_EVIDENCE_CLIP_MARK)
        assert rec["predicate_clipped"] is True
        assert len(rec["predicate"].encode("utf-8")) <= _EVIDENCE_CLIP_BYTES
        # the digest covers the FULL declared text: the caller who
        # declared the bar recomputes it from THEIR text and matches
        assert rec["predicate_digest"] == sha16("z" * LONG_PREDICATE)
        # the row itself stays under the frozen cap
        assert len(json.dumps(rec, ensure_ascii=False)
                   .encode("utf-8")) + 1 <= _MAX_ROW_BYTES

    def test_short_predicate_keeps_today_exact_key_set(self):
        """Unclipped bars are byte-identical to today — the clip adds
        its key ONLY on clipped rows (law: additive, never noisy)."""
        rec = loop_outcome_record("until", True, 1, "python -m pytest -q")
        assert "predicate_clipped" not in rec
        assert rec["predicate"] == "python -m pytest -q"
        assert rec["predicate_digest"] == sha16("python -m pytest -q")

    def test_long_condition_loop_lands_an_honest_row(self, tmp_path):
        """Integration: a REAL finished loop with a fat declared bar
        never refuses on the outcome append — the clip keeps the row
        under the cap, marked, digest exact."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        claim = "every branch is covered: " + "w" * LONG_PREDICATE
        outs = [FakePopen(stdout="NO"),     # pre-verdict
                FakePopen(stdout="step"),   # round 1 ask
                FakePopen(stdout="did"),    # round 1 do
                FakePopen(stdout="YES")]    # round 1 verdict
        with mock.patch(SYNC_SPAWN, side_effect=outs):
            res = agent.until("coverage", condition=claim, max_iter=1)
        assert res["achieved"] is True
        row = [r for r in records(log) if r["label"] == "loop"][0]
        assert row["predicate"].endswith(_EVIDENCE_CLIP_MARK)
        assert row["predicate_clipped"] is True
        assert row["predicate_digest"] == sha16(claim)
        assert len(raw_lines(log)[-1]) + 1 <= _MAX_ROW_BYTES
        assert verify_chain(log)["ok"] is True

    def test_fat_gate_output_rides_bounded_on_the_next_row(self, tmp_path):
        """The other row-fattening field: a gate CLI's output rides
        `last_gate` onto the next agent run. TWO guards keep it
        bounded, pinned both: the SOURCE clip (`GATE_OUT_CLIP` at
        `_gate_ev` — today's behavior, an honest `…` tail with the
        exact `{"ok", "output"}` shape), and the ROW-seam clip
        (defense in depth over any other `_gate_last` producer:
        marked `clipped: true`, frozen mark, digest-free text)."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path), memory=False) \
            .with_config(run_log=str(log))
        with mock.patch(GATE_SPAWN,
                        return_value=gate_proc(1, "f" * LONG_PREDICATE)):
            assert agent.gate("failing suite") is False
        with mock.patch(SYNC_SPAWN, return_value=FakePopen(stdout="ok")):
            agent.ask("what failed?")
        ask_row = records(log)[1]
        # source guard: the gate evidence itself is already a tail clip
        assert len(ask_row["last_gate"]["output"]) <= GATE_OUT_CLIP
        assert "clipped" not in ask_row["last_gate"]
        assert len(raw_lines(log)[1]) + 1 <= _MAX_ROW_BYTES
        # row-seam guard: a `_gate_last` fatter than the source clip
        # can produce (None of ranger's own paths does today — the
        # guard is for any future producer) is still clipped, MARKED
        agent._gate_last = (False, "g" * LONG_PREDICATE)
        with mock.patch(SYNC_SPAWN, return_value=FakePopen(stdout="ok")):
            agent.ask("and now?")
        fat_row = records(log)[-1]
        assert fat_row["last_gate"]["output"].endswith(_EVIDENCE_CLIP_MARK)
        assert fat_row["last_gate"]["clipped"] is True
        assert len(fat_row["last_gate"]["output"]
                   .encode("utf-8")) <= _EVIDENCE_CLIP_BYTES
        assert len(raw_lines(log)[-1]) + 1 <= _MAX_ROW_BYTES
        assert verify_chain(log)["ok"] is True


class TestChainLockConcurrency:
    """The `_CHAIN_LOCK` contract: N threads × M strict appends into
    ONE shared log maximize interleaving at a barrier — the read-tail
    + append pair must be atomic per row or two threads chain onto
    the same predecessor and the file ends short or broken."""

    def test_threaded_strict_appends_chain_exactly(self, tmp_path):
        """N threads × M strict appends at a barrier: verify_chain ok
        with EXACTLY N·M rows — the _CHAIN_LOCK contract itself."""
        log = tmp_path / "s.jsonl"

        def worker(idx, barrier, failures):
            barrier.wait()                      # maximize interleaving
            for j in range(APPENDS):
                try:
                    append_run_log(log, {"ts": f"t{idx}-{j}",
                                         "label": "ask", "status": "ok",
                                         "worker": idx})
                except RangerError as exc:
                    failures.append(exc)

        barrier = threading.Barrier(THREADS)
        failures: "list[RangerError]" = []
        threads = [threading.Thread(target=worker,
                                   args=(i, barrier, failures))
                  for i in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert failures == [], f"strict appends refused: {failures}"
        assert verify_chain(log) == {"ok": True, "rows": THREADS * APPENDS,
                                     "broken_at": None}
        # exactly N·M rows: nothing lost, nothing duplicated
        assert len(records(log)) == THREADS * APPENDS


class TestForgedOversizedLine:
    """The growth branch of `_tail_window_lines` is DEAD for compliant
    logs by construction (`_MAX_ROW_BYTES` < `_TAIL_WINDOW`) — but a
    foreign or forged over-window line is still possible on disk, and
    the tail read + `verify_chain` must digest it WHOLE, never
    mis-digest a partial line (review §6's pathological growth, now
    bounded: the window needs at most one widening step)."""

    def test_forged_over_window_line_digests_whole_and_chains(self,
                                                              tmp_path):
        """The pin that found the tail-read bug: a newline-TERMINATED
        line larger than the first window is whole only after the
        growth loop widens — its terminal newline is not proof."""
        log = tmp_path / "s.jsonl"
        append_run_log(log, {"ts": "a", "label": "ask", "status": "ok"})
        first = raw_lines(log)[0]
        # a hand-FORGED law-abiding row whose LINE is > _TAIL_WINDOW
        forged_rec = {"ts": "b", "label": "ask", "status": "ok",
                      "prev": hashlib.sha256(first).hexdigest(),
                      "pad": "x" * FORGED_PAD}
        forged = json.dumps(forged_rec, ensure_ascii=False).encode()
        assert len(forged) > _TAIL_WINDOW, (
            "the forged line must beat the first read window")
        with log.open("ab") as fh:
            fh.write(forged + b"\n")
        assert verify_chain(log) == {"ok": True, "rows": 2,
                                     "broken_at": None}
        # the next strict append digests the WHOLE forged line — the
        # growth loop widened past it instead of hashing a fragment
        append_run_log(log, {"ts": "c", "label": "ask", "status": "ok"})
        assert json.loads(raw_lines(log)[2])["prev"] == \
            hashlib.sha256(forged).hexdigest()
        assert verify_chain(log) == {"ok": True, "rows": FORGED_FILE_ROWS,
                                     "broken_at": None}


class TestOutcomeAppendSequencing:
    """Law 3 sequencing: the loop outcome row is appended AFTER the
    result is composed (and, in the rollback arm, AFTER the tree is
    restored). When that strict append refuses, the RangerError
    reaches the caller — a refused record refuses the call, never a
    silent skip — and the side effects that already happened (the
    restore) stay honest."""

    def test_red_budget_outcome_refusal_after_rollback(self, tmp_path):
        """The one composition window ranger itself controls: with
        `rollback_on_fail` armed and a red budget, the tree restore
        runs BETWEEN the last round's rows and the outcome append. A
        real-world reachable refusal: the run_log lives in an
        untracked subtree the restore sweeps away. Then the outcome
        append refuses — the caller sees the RangerError, the tree
        was already restored, and the rounds' rows were on disk at
        restore time (proof captured by the mocked rollback)."""
        logdir = tmp_path / "logs"
        logdir.mkdir()
        log = logdir / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path), memory=False) \
            .with_config(run_log=str(log))
        proof = {}
        gates = iter([gate_proc(1, "nope"), gate_proc(1, "still nope")])
        outs = [FakePopen(stdout="the plan"), FakePopen(stdout="tried")]
        with mock.patch.object(Ranger, "snapshot",
                               side_effect=fake_snapshot), \
                mock.patch.object(Ranger, "rollback", side_effect=vanishing_rollback(
                    logdir, log, proof)), \
                mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            with pytest.raises(RangerError, match="does not exist"):
                agent.until("make tests pass",
                            gate_cmd="python -m pytest -q",
                            max_iter=1, rollback_on_fail=True)
        # sequencing pinned: restore ran AFTER all four round rows
        # (gate, ask, do, gate) landed and BEFORE the outcome append
        assert proof["rows_at_restore"] == PRE_RESTORE_ROWS
        assert not logdir.exists(), (
            "the strict outcome append must refuse, never re-create "
            "the directory ranger never creates")

    def test_green_loop_refuses_when_dir_vanishes_midloop(self, tmp_path):
        """The green arm: the loop's own strict row seams refuse a
        vanished log directory — the FIRST strict append after the
        vanishing (here: the proving gate's record) raises through
        until() to the caller, and the outcome row is never even
        formed on a refused seam."""
        logdir = tmp_path / "logs"
        logdir.mkdir()
        log = logdir / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path), memory=False) \
            .with_config(run_log=str(log))
        gates = iter([gate_proc(1, "red"), gate_proc(0, "green")])
        outs = [FakePopen(stdout="the plan"), FakePopen(stdout="did")]

        def vanishing_gate(*a, **k):
            proc = next(gates)
            shutil.rmtree(logdir)     # the dir dies mid-loop
            return proc
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=vanishing_gate), \
                pytest.raises(RangerError, match="does not exist"):
            agent.until("make tests pass",
                        gate_cmd="python -m pytest -q", max_iter=1)
        assert not logdir.exists()
        assert not log.exists(), (
            "a refused seam must leave nothing behind — the outcome "
            "row never formed")
