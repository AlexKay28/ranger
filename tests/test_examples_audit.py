"""Issue #90: audit_trail.py teaches the `ranger.verify_chain` seam.

The example extends the run_log recipe with an exit-time chain check
and the caller-side verifier has no example before it — this pins the
example's verify logic against the REAL runlog machinery, all spawns
mocked (no harness CLI, no auth): a green session's just-written log
verifies, a tampered middle row is pinpointed at its exact index, and
main() runs end to end printing one honest line per record kind.
"""

import importlib.util
from pathlib import Path
from unittest import mock

from ranger import Ranger

from _fakes import FakePopen

REPO = Path(__file__).resolve().parent.parent
EXAMPLE = REPO / "examples" / "monitoring" / "audit_trail.py"
SYNC_SPAWN = "ranger._engine._Popen"
GATE_SPAWN = "ranger.subprocess.Popen"
GATE_PID = 99          # any int: the gate seam never surfaces the pid
LOOP_MAX_ITER = 3      # the example's bounded-loop round budget


def _audit_trail():
    """Import the example module (import-safe: main-guarded)."""
    spec = importlib.util.spec_from_file_location("audit_trail", EXAMPLE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _gate_proc(rc, out=""):
    """A mocked finished shell proc for the gate() seam."""
    proc = mock.Mock()
    proc.pid = GATE_PID
    proc.returncode = rc
    proc.communicate = mock.Mock(return_value=(out, ""))
    return proc


def _one_green_round(log):
    """Write a real chained log with the machinery: red pre-gate, one
    ask+do round, green gate, loop outcome row."""
    agent = Ranger(cwd=".").with_config(run_log=str(log))
    gates = iter([_gate_proc(1, "no"), _gate_proc(0, "yes")])
    outs = [FakePopen(stdout="step"), FakePopen(stdout="did")]
    with mock.patch(SYNC_SPAWN, side_effect=outs), \
            mock.patch(GATE_SPAWN,
                       side_effect=lambda *a, **k: next(gates)):
        res = agent.until("make tests pass",
                          gate_cmd="python -m pytest -q",
                          max_iter=LOOP_MAX_ITER)
    assert res["achieved"] is True


class TestAuditTrailChainCheck:
    """The exit-time audit the example runs over its own log."""

    def test_green_session_chain_report_is_ok(self, tmp_path):
        log = tmp_path / "s.jsonl"
        _one_green_round(log)
        report = _audit_trail().chain_report(log)
        assert "chain ok" in report and "5 rows link" in report

    def test_tampered_middle_row_is_pinpointed(self, tmp_path):
        log = tmp_path / "s.jsonl"
        _one_green_round(log)
        rows = log.read_text().splitlines()
        broken = rows[1].replace('"ask"', '"ASK"')   # edit a middle row
        log.write_text("\n".join([rows[0], broken] + rows[2:]) + "\n")
        report = _audit_trail().chain_report(log)
        assert "chain BROKEN at row 2 of 5" in report

    def test_main_prints_every_record_kind_and_verifies(self, tmp_path,
                                                         monkeypatch,
                                                         capsys):
        """main() runs end to end on mocked spawns: per-run lines, the
        differently-shaped loop row (deliberately no costs_delta), and
        the final honest chain verdict."""
        monkeypatch.chdir(tmp_path)
        gates = iter([_gate_proc(1, "no"), _gate_proc(0, "yes")])
        outs = [FakePopen(stdout="step"), FakePopen(stdout="did")]
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            _audit_trail().main()
        out = capsys.readouterr().out
        assert "achieved: True · iterations: 1" in out
        assert "5 runs, 0 refused/errored" in out
        assert "bar: grep -q 'ranger' README.md" in out  # the loop row
        assert "chain ok: 5 rows link" in out
