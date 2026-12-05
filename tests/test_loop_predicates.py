"""Issue #76: loop predicates in the run_log — the definition-of-done.

The audit trail proved a gate passed but never WHAT "done" was
declared to mean: until()/resolve()/fix() verdicts landed as the
gate's boolean while the caller's declared condition string never
reached the log — goalpost drift was undetectable a month later.
Every FINISHED bounded loop (achieved, exhausted-red, vacuous-green,
zero-round budget; sync and async twins) now appends ONE loop-outcome
record carrying the declared predicate text plus its `digest_prefix`
digest BESIDE the final verdict (`ok`) and the rounds count. Purely
additive: today's rows keep their exact key sets, run_log OFF changes
nothing, and every row rides the issue-#75 hash chain unchanged. All
subprocess calls mocked; every test is filesystem-isolated under
pytest's tmp_path.
"""

import asyncio
import hashlib
import json
import subprocess
from unittest import mock

from ranger import Ranger, verify_chain

from _fakes import FakePopen

SYNC_SPAWN = "ranger._engine._Popen"
GATE_SPAWN = "ranger.subprocess.Popen"
ASYNC_SPAWN = "asyncio.create_subprocess_exec"

#: the frozen goal-fallback sentence — `_verdict`'s own check text,
#: reused by the predicate resolver, never an invention
FALLBACK = "the goal is fully achieved: {goal}"


def records(path):
    """Parse the audit log into record dicts, one per JSONL line."""
    return [json.loads(line) for line in path.read_text().splitlines()]


def loop_rows(path):
    """The log's loop-outcome records (issue #76 — exactly one per
    FINISHED bounded loop)."""
    return [r for r in records(path) if r["label"] == "loop"]


def raw_lines(path):
    """The log's on-disk line BYTES, excluding newlines — the exact
    bytes the frozen #75 digest recipe hashes."""
    return [ln for ln in path.read_bytes().split(b"\n") if ln.strip()]


def gate_proc(rc, out=""):
    """Mock finished shell proc for the gate() subprocess seam."""
    p = mock.Mock()
    p.pid = 99
    p.returncode = rc
    p.communicate = mock.Mock(return_value=(out, ""))
    return p


def sha16(text):
    """The digest family's recipe, recomputed independently (law 5)."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def fake_exec_answer(stdout):
    """Async spawn fake answering `stdout`, test_run_log's shape."""
    async def fake_exec(*cmd, **kw):
        class P:
            pid = 4242
            returncode = 0

            async def communicate(self):
                return stdout.encode(), b""

            async def wait(self):
                return 0
        return P()
    return fake_exec


def _run_until_green_on_two(agent, log, **ov):
    """until(gate_cmd) red pre-check → red round 1 → green round 2.

    Returns the loop's result; the mocks prove the outcome row lands
    AFTER the proving gate row, on the same chain.
    """
    gates = iter([gate_proc(1, "2 failed"),
                  gate_proc(1, "still red"),
                  gate_proc(0, "all good")])
    outs = [FakePopen(stdout=s) for s in
            ("step one", "did one", "step two", "did two")]
    with mock.patch(SYNC_SPAWN, side_effect=outs), \
            mock.patch(GATE_SPAWN,
                       side_effect=lambda *a, **k: next(gates)):
        return agent.until("make tests pass",
                           gate_cmd="python -m pytest -q",
                           max_iter=3, **ov)


class TestOutcomeRow:
    """One loop-outcome record per FINISHED bounded loop — predicate,
    digest and verdict on the SAME row (issue #76's core demand)."""

    def test_achieved_round_two_carries_gate_command_predicate(self,
                                                               tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        res = _run_until_green_on_two(agent, log)
        assert (res["achieved"], res["iterations"]) == (True, 2)
        rows = loop_rows(log)
        assert len(rows) == 1                     # exactly one per loop
        row = rows[0]
        # predicate + verdict (kind, ok, status) sit on the SAME row
        assert (row["kind"], row["ok"], row["status"]) == ("until", True, "ok")
        assert row["iterations"] == 2
        assert (row["predicate"], row["predicate_digest"]) == \
            ("python -m pytest -q", sha16("python -m pytest -q"))
        # model-free like the gate row; never fabricated costs (the
        # loop spans runs that carry their own)
        assert (row["backend"], row["model"]) == (None, None)
        assert "costs_delta" not in row          # never fabricated (see
        # loop_outcome_record: the loop spans runs that carry their own)
        assert "budget_exhausted" not in row

    def test_outcome_row_is_the_loop_s_last_evidence_on_the_chain(self,
                                                                   tmp_path):
        """The loop's outcome row lands AFTER the proving gate row —
        end of the chain, same as any audit tool reads it."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        _run_until_green_on_two(agent, log)
        all_rows = records(log)
        assert all_rows[-1] is not None
        assert all_rows[-1]["label"] == "loop"
        assert [r["label"] for r in all_rows] == \
            ["gate", "ask", "do", "gate", "ask", "do", "gate", "loop"]

    def test_exhausted_red_carries_predicate_too(self, tmp_path):
        """The reader sees what done meant EVEN WHEN IT FAILED — the
        goalpost-drift question is at its sharpest on a red budget."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        gates = iter([gate_proc(1, "nope"), gate_proc(1, "nope"),
                      gate_proc(1, "still nope")])
        outs = [FakePopen(stdout=s) for s in ("s1", "d1", "s2", "d2")]
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            res = agent.until("make tests pass", max_iter=2,
                              gate_cmd="python -m pytest -q")
        assert res["achieved"] is False and res["iterations"] == 2
        row = loop_rows(log)[0]
        assert row["ok"] is False
        assert row["iterations"] == 2
        assert row["predicate"] == "python -m pytest -q"
        assert row["predicate_digest"] == sha16("python -m pytest -q")

    def test_spend_budget_stop_marks_the_outcome_row(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        gates = iter([gate_proc(1, "nope"), gate_proc(1, "nope")])
        outs = [FakePopen(stdout="step"), FakePopen(stdout="did")]
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            res = agent.until("make tests pass", max_iter=5,
                              gate_cmd="python -m pytest -q",
                              token_budget=1)   # the spend stops round 2
        assert res["achieved"] is False
        assert res["budget_exhausted"] is True
        row = loop_rows(log)[0]
        assert row["ok"] is False and row["iterations"] == 1
        assert row["budget_exhausted"] is True   # the honest why on-row
        assert row["predicate"] == "python -m pytest -q"

    def test_vacuous_green_precheck_records_zero_iterations(self,
                                                            tmp_path):
        """A loop that finishes green BEFORE round 1 appends its
        outcome row too — ok=True, iterations=0 is exactly the
        vacuous-green signature, never masquerading as work."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        with mock.patch(GATE_SPAWN, return_value=gate_proc(0, "fine")):
            res = agent.until("make tests pass",
                              gate_cmd="python -m pytest -q")
        assert res["already_green"] is True
        row = loop_rows(log)[0]
        assert row["ok"] is True and row["iterations"] == 0
        assert row["predicate"] == "python -m pytest -q"

    def test_async_twin_records_identical_outcome_row(self, tmp_path):
        """Byte-identical evidence by construction: the async twin's
        outcome row is built by the SAME record seam."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        gates = iter([gate_proc(1, "no"), gate_proc(1, "no"),
                      gate_proc(0, "yes")])

        async def fake_exec(*cmd, **kw):
            class P:
                pid = 4242
                returncode = 0

                async def communicate(self):
                    return b"did it", b""

                async def wait(self):
                    return 0
            return P()

        with mock.patch(ASYNC_SPAWN, new=fake_exec), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            res = asyncio.run(agent.until_async(
                "make tests pass", gate_cmd="python -m pytest -q",
                max_iter=3))
        assert res["achieved"] is True
        row = loop_rows(log)[0]
        assert row["kind"] == "until"
        assert row["ok"] is True and row["iterations"] == 2
        assert row["predicate"] == "python -m pytest -q"
        assert row["predicate_digest"] == sha16("python -m pytest -q")


class TestPredicateForms:
    """Every branch of the resolver quotes machinery that already
    gates the loop (law 3) — gate_cmd, its documented `part1 && part2`
    sequence semantics, the condition claim, the frozen fallback."""

    def test_resolve_gate_sequence_predicate_is_the_documented_and(self,
                                                                  tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        seq = ["python -m pytest -q", "python -m pytest -q -k parse"]
        gates = iter([gate_proc(1, "pre red"),   # pre-list: 1st part red
                      gate_proc(0, "all"),       # round: part 1 green
                      gate_proc(0, "parse")])    # round: part 2 green
        outs = [FakePopen(stdout="the plan"), FakePopen(stdout="did")]
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            res = agent.resolve("cover parse()", gate_cmd=seq, max_iter=1)
        assert res["status"] == "PASS"
        row = loop_rows(log)[0]
        assert row["kind"] == "resolve"
        assert row["predicate"] == "python -m pytest -q && python -m pytest -q -k parse"
        assert row["predicate_digest"] == sha16(row["predicate"])

    def test_fix_red_budget_carries_its_bar(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        gates = iter([gate_proc(1, "nope"), gate_proc(1, "nope")])
        outs = [FakePopen(stdout="the diagnosis"),
                FakePopen(stdout="tried a fix")]
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            res = agent.fix("test_tokens fails",
                            gate_cmd="python -m pytest -q -k tokens",
                            max_iter=1)
        assert res["status"] == "FAILED"
        row = loop_rows(log)[0]
        assert row["kind"] == "fix" and row["ok"] is False
        assert row["iterations"] == 1
        assert row["predicate"] == "python -m pytest -q -k tokens"

    def test_condition_form_records_the_claim_string(self, tmp_path):
        """The codebase's `condition` is a DECLARED string the agent
        verdicts YES/NO on — that string IS the predicate (there is no
        callable form to introspect in this API; never invented)."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        claim = "all parse() branches are covered"
        outs = [FakePopen(stdout="NO"),          # pre-verdict
                FakePopen(stdout="step"),        # round 1 ask
                FakePopen(stdout="did"),         # round 1 do
                FakePopen(stdout="YES")]         # round 1 verdict
        with mock.patch(SYNC_SPAWN, side_effect=outs):
            res = agent.until("coverage", condition=claim, max_iter=1)
        assert res["achieved"] is True
        assert res["last_gate"]["kind"] == "condition"
        row = loop_rows(log)[0]
        assert row["predicate"] == claim
        assert row["predicate_digest"] == sha16(claim)
        assert row["ok"] is True

    def test_fallback_predicate_is_the_frozen_goal_sentence(self,
                                                             tmp_path):
        """Neither gate_cmd nor condition: the declared bar is the
        frozen fallback sentence _verdict itself checks — reused, so
        the log shows the exact verdict text shipped against."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        goal = "world peace in the test suite"
        with mock.patch(SYNC_SPAWN, return_value=FakePopen(stdout="NO")):
            res = agent.until(goal, max_iter=0)  # zero rounds, red pre
        assert res["achieved"] is False
        row = loop_rows(log)[0]
        expect = FALLBACK.format(goal=goal)
        assert row["predicate"] == expect
        assert row["predicate_digest"] == sha16(expect)
        assert row["ok"] is False and row["iterations"] == 0

    def test_resolve_zero_round_budget_records_the_red_outcome(self,
                                                                tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        with mock.patch(SYNC_SPAWN, return_value=FakePopen(stdout="NO")):
            res = agent.resolve("cover parse()", condition="it is done",
                                max_iter=0)
        assert res["status"] == "FAILED"
        row = loop_rows(log)[0]
        assert row["kind"] == "resolve"
        assert row["ok"] is False and row["iterations"] == 0
        assert row["predicate"] == "it is done"


class TestHonestAdditivity:
    """Read-only addition: today's rows keep their EXACT key sets, the
    chain is untouched, and run_log OFF changes nothing anywhere."""

    def test_non_loop_rows_keep_today_exact_key_set(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        _run_until_green_on_two(agent, log)
        for r in records(log):
            if r["label"] == "loop":
                continue
            assert "predicate" not in r
            assert "predicate_digest" not in r
        gate_row = records(log)[0]
        assert set(gate_row) == {"ts", "label", "backend", "model",
                                 "prompt_chars", "prompt_sha", "status",
                                 "ok", "costs_delta", "prev"}
        # a direct (non-loop) gate and check keep the same shape too
        with mock.patch(GATE_SPAWN, return_value=gate_proc(0, "fine")):
            agent.gate("true")
        with mock.patch(SYNC_SPAWN, return_value=FakePopen(stdout="NO")):
            assert agent.check("all good") is False
        for r in records(log)[-2:]:
            assert "predicate" not in r

    def test_attempt_is_not_a_bounded_loop_no_outcome_row(self,
                                                          tmp_path):
        """attempt() shares _verdict but runs ONE round — the issue-#76
        trail is for bounded loops; attempt keeps today's shape."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        gates = iter([gate_proc(1, "no"), gate_proc(0, "yes")])
        outs = [FakePopen(stdout="did it")]
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            res = agent.attempt("fix it",
                                gate_cmd="python -m pytest -q")
        assert res["passed"] is True
        assert loop_rows(log) == []

    def test_off_by_default_writes_nothing_anywhere(self, tmp_path):
        agent = Ranger(cwd=str(tmp_path))
        _run_until_green_on_two(agent, None)
        assert list(tmp_path.rglob("*")) == [], (
            "no run_log option — the outcome row adds nothing either")

    def test_per_call_run_log_arms_the_outcome_row(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path), memory=False)
        res = _run_until_green_on_two(agent, log, run_log=str(log))
        assert res["achieved"] is True
        row = loop_rows(log)[0]
        assert row["predicate"] == "python -m pytest -q"

    def test_interrupt_appends_no_outcome_row(self, tmp_path):
        """An interrupted loop never completed — no record, like every
        interrupted run (the partial state survives in the raised
        payload, not the log)."""
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        gates = iter([gate_proc(1, "no")])
        hung = FakePopen(communicate_exc=KeyboardInterrupt())
        with mock.patch(SYNC_SPAWN, return_value=hung), \
                mock.patch("ranger._engine.os.killpg"), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            try:
                agent.until("goal", gate_cmd="true", max_iter=1)
                raise AssertionError("interrupt must propagate")
            except KeyboardInterrupt:
                pass
        assert loop_rows(log) == []


class TestChainParticipation:
    """The outcome rows ride the issue-#75 chain unchanged: same
    `_chained_append` path, same frozen recipe, verify_chain green."""

    def test_predicate_row_rejoins_the_chain(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        lines_before = len(raw_lines(log)) if log.exists() else 0
        _run_until_green_on_two(agent, log)
        lines = raw_lines(log)
        assert len(lines) == lines_before + 8
        loop_idx = [i for i, ln in enumerate(lines)
                    if json.loads(ln)["label"] == "loop"][0]
        # the outcome row links onto its predecessor and the next
        # strict append links onto IT — recomputed with plain hashlib
        prev = lines[loop_idx - 1]
        assert json.loads(lines[loop_idx])["prev"] == \
            hashlib.sha256(prev).hexdigest()
        with mock.patch(SYNC_SPAWN, return_value=FakePopen(stdout="ok")):
            agent.ask("after the loop")          # a successor row
        lines = raw_lines(log)
        assert json.loads(lines[-1])["prev"] == \
            hashlib.sha256(lines[loop_idx]).hexdigest()
        assert verify_chain(log)["ok"] is True

    def test_two_loops_two_outcome_rows_one_chain(self, tmp_path):
        log = tmp_path / "s.jsonl"
        agent = Ranger(cwd=str(tmp_path)) \
            .with_config(run_log=str(log))
        _run_until_green_on_two(agent, log)
        _run_until_green_on_two(agent, log)
        rows = loop_rows(log)
        assert len(rows) == 2
        assert verify_chain(log)["ok"] is True
        assert verify_chain(log)["rows"] == len(raw_lines(log))
