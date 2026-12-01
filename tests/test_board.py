"""Issue #68 (phase 1): the opt-in shared board — cross-agent visibility.

`ranger.Board` posts one row per COMPLETED dialogue run at the
run-completion seam (errored/interrupted/pure labels never post) and
reads the latest rows back into composed prompts of ATTACHED agents
only, framed with the debate's NOT-verified header. Pure fact labels
never read the board; `board=None` (the default) keeps composed
prompts byte-identical to a no-board run. All subprocess seams are
mocked — no CLIs, no live agents, no wall-clock waits.
"""

import asyncio
import subprocess
from unittest import mock

import pytest

import ranger
from ranger import Board, Ranger, RangerError, RangerTimeout
from ranger._board import BOARD_HEADER, BOARD_LABELS
from ranger._contracts import _BOARD_BUDGET, _PURE_LABELS
from ranger._util import _RUN_KEYS

from _fakes import FakePopen

SYNC_SPAWN = "ranger._engine._Popen"
ASYNC_SPAWN = "asyncio.create_subprocess_exec"
GATE_SPAWN = "ranger.subprocess.Popen"

#: the run-option key set as of origin/main (221309d) — the board
#: keys are pinned as pure growth, nothing else may ride along
_BASE_RUN_KEYS = frozenset({
    "model", "timeout", "auto", "session", "agent", "mode", "title",
    "thinking", "pretty", "memory", "skills", "effort", "stats",
    "backend", "memory_budget", "retries", "env", "allow", "deny",
    "dry_run", "skills_budget", "evidence", "env_deny", "run_log",
    "lean_env", "child_limits", "capacity_check",
})

#: the header's NOT-verified fragment, verbatim from _debate's
#: battle-tested framing — pinned here so the wording cannot drift
NOT_VERIFIED = "NOT verified — challenge it with facts if it is wrong"


def fake_agent(stdout="ok"):
    return FakePopen(stdout=stdout)


def gate_proc(rc, out=""):
    p = mock.Mock()
    p.pid = 99
    p.returncode = rc
    p.communicate = mock.Mock(return_value=(out, ""))
    return p


class _FakeAsyncProc:
    returncode = 0

    def __init__(self, answer):
        self._answer = answer

    async def communicate(self):
        return self._answer.encode(), b""

    async def wait(self):
        return 0


def async_factory(answer):
    async def factory(*cmd, **kw):
        return _FakeAsyncProc(answer)
    return factory


class TestOffByDefault:
    """No board anywhere → zero behavior change: byte-identical
    composed prompts, only the pinned key-growth in _RUN_KEYS."""

    def test_class_defaults_are_off(self):
        assert Ranger.board is None
        assert Ranger.board_name is None
        assert Ranger.board_budget == _BOARD_BUDGET == 4000
        agent = Ranger(cwd=".")
        assert agent.board is None and agent.board_name is None

    def test_run_keys_grew_by_exactly_the_board_trio(self):
        # issue #74 added `idempotent_effectful` after the board trio —
        # pinned as the same kind of additive growth, nothing else rides along
        assert set(_RUN_KEYS) == _BASE_RUN_KEYS | {
            "board", "board_name", "board_budget",
            "idempotent_effectful"}

    def test_composed_prompt_is_byte_identical_to_no_board_run(self):
        """The board block contributes exactly '': the pre-#68
        composition formula (grants + recall + request + effort,
        with NO board term) still reproduces _prepare_run's rendered
        prompt char for char, with history, grants and effort all
        in play — and pure + dialogue labels both."""
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            skill = Path(td) / "ops.md"
            skill.write_text("# ops\nbe terse. " * 20, encoding="utf-8")
            agent = Ranger(cwd=td, memory=True, effort="low",
                           skills=[skill, "stay terse"])
            agent.context.append({"role": "user", "content": "earlier turn"})
        for label in ("do", "ask", "search", "check"):
            prep = agent._prepare_run("do the thing", label, {})
            o = prep["o"]
            opts, _, adapter, _ = agent._resolve_run_options(label, {})
            effort = (o["effort"] or "medium").lower()
            prose_grants, skill_files = agent._collect_skills(o["skills"])
            manual = agent._compose_prompt  # board rides inside — so the
            # byte-identity pin must be the OLD formula, assembled by
            # hand from the named blocks WITHOUT any board term
            legacy = (agent._grants_block(prose_grants)
                      + agent._recall_block(o, label)
                      + "do the thing"
                      + agent._effort_directive(effort))
            _, legacy_full = adapter.build_cmd(o, legacy, skill_files)
            assert legacy_full == prep["full_prompt"], (
                f"label={label}: the board must add nothing "
                f"(got {len(prep['full_prompt']) - len(legacy_full)} chars)")

    def test_board_block_is_empty_for_every_default_agent(self):
        agent = Ranger(cwd=".", memory=False)
        o = {"board": None, "board_name": None, "board_budget": 4000}
        for label in ("ask", "do", "check", "search"):
            assert agent._board_block(o, label) == ""


class TestSeamRefusals:
    """Bad board policies refuse at the shared options seam — before
    any snapshot or spawn (law 5) — and duplicate attach names refuse
    at attach time."""

    def test_bad_board_types_refuse(self):
        agent = Ranger(cwd=".")
        with mock.patch(SYNC_SPAWN) as spawn:
            for bad in (42, "board", [1], {"k": 1}, Board):
                # pass the CLASS itself (an instance is the only truth)
                with pytest.raises(ValueError, match="board"):
                    agent.ask("hi", board=bad)
            spawn.assert_not_called()

    def test_board_without_a_name_refuses(self):
        agent = Ranger(cwd=".")
        board = Board()
        for bad in (None, "", "   ", 42, ["x"]):
            with pytest.raises(ValueError, match="board_name"):
                agent.ask("hi", board=board, board_name=bad)

    def test_name_without_a_board_refuses(self):
        agent = Ranger(cwd=".")
        with mock.patch(SYNC_SPAWN) as spawn:
            with pytest.raises(ValueError, match="board_name"):
                agent.ask("hi", board=None, board_name="scout")
            spawn.assert_not_called()

    def test_bad_board_budget_refuses(self):
        agent = Ranger(cwd=".")
        with mock.patch(SYNC_SPAWN) as spawn:
            for bad in (0, -5, True, 3.5, "many"):
                with pytest.raises(ValueError, match="board_budget"):
                    agent.ask("hi", board_budget=bad)
            spawn.assert_not_called()

    def test_attach_duplicate_name_refuses_before_any_spawn(self):
        board = Board()
        first = board.attach(Ranger(cwd="."), name="scout")
        with mock.patch(SYNC_SPAWN) as spawn:
            with pytest.raises(ValueError, match="already attached"):
                board.attach(Ranger(cwd="."), name="scout")
            # the FIRST scout still composes fine — one refusal, no
            # cross-contamination of the accepted registration
            with mock.patch(SYNC_SPAWN, return_value=fake_agent("ok")):
                assert first.ask("hi") == "ok"
            spawn.assert_not_called()

    def test_attach_bad_name_or_agent_refuses(self):
        board = Board()
        for bad in ("", "   ", 42, None):
            with pytest.raises(ValueError, match="name"):
                board.attach(Ranger(cwd="."), name=bad)
        with pytest.raises(TypeError, match="Ranger"):
            board.attach(object(), name="not-an-agent")
        assert board.rows() == []          # nothing ever posted

    def test_quote_validates_board_policies_too(self):
        agent = Ranger(cwd=".")
        with pytest.raises(ValueError, match="board"):
            agent.quote("hi", board=42)
        with pytest.raises(ValueError, match="board_budget"):
            agent.quote("hi", board_budget=0)


class TestWriteCadence:
    """ONE row per COMPLETED eligible run, at the run-completion
    seam. Errored/interrupted runs never post; pure labels never
    post; loop rounds post per completed round; the async twin is
    identical (one seam)."""

    def test_completed_ask_posts_exactly_one_row(self):
        board = Board()
        agent = board.attach(Ranger(cwd=".", memory=False), name="scout")
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("found it")):
            assert agent.ask("look around") == "found it"
        rows = board.rows()
        assert len(rows) == 1
        r = rows[0]
        assert r == {"name": "scout", "ts": r["ts"],
                     "label": "ask", "text": "found it"}
        assert r["ts"].endswith("+00:00")           # honest: UTC

    def test_errored_run_posts_nothing(self):
        board = Board()
        agent = board.attach(Ranger(cwd=".", timeout=5, retries=0),
                             name="scout")
        boom = subprocess.TimeoutExpired(cmd="x", timeout=5)
        with mock.patch(SYNC_SPAWN, side_effect=boom):
            with pytest.raises(RangerTimeout, match="timed out after 5"):
                agent.ask("hi")
        assert board.rows() == []

    def test_interrupted_run_posts_nothing(self):
        board = Board()
        agent = board.attach(Ranger(cwd="."), name="scout")
        hung = FakePopen(communicate_exc=KeyboardInterrupt())
        with mock.patch(SYNC_SPAWN, return_value=hung), \
                mock.patch("ranger._engine.os.killpg"):
            with pytest.raises(KeyboardInterrupt):
                agent.ask("hi")
        assert board.rows() == []

    @pytest.mark.parametrize("call", [
        lambda a: a.search("where is usage documented?"),
        lambda a: a.check("all tests pass"),
        lambda a: a.summarize("README.md"),
        lambda a: a.read("README.md", "what is this?"),
        lambda a: a.test(),
        lambda a: a.lint(),
        lambda a: a.diagnose("Traceback"),
        lambda a: a.critique("src"),
        lambda a: a.trace("parse_output"),
    ])
    def test_pure_labels_never_post(self, call):
        board = Board()
        agent = board.attach(Ranger(cwd=".", memory=False), name="scout")
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("YES")):
            call(agent)
        assert board.rows() == []

    def test_extract_never_posts_either(self):
        board = Board()
        agent = board.attach(Ranger(cwd=".", memory=False), name="scout")
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("[]")):
            agent.extract("things", keys=["name"])
        assert board.rows() == []

    def test_eligible_dialogue_labels_post(self):
        board = Board()
        agent = board.attach(Ranger(cwd=".", memory=False), name="scout")
        assert BOARD_LABELS == {"ask", "do", "edit", "write"}
        assert not (BOARD_LABELS & _PURE_LABELS)
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("ask reply")):
            agent.ask("hi")
        gates = iter([gate_proc(1, "2 failed"), gate_proc(0, "all good")])
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("fake report")), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            agent.until("goal", gate_cmd="true", max_iter=1)
        # the round's ask AND do each posted (plus the direct ask above);
        # the harness gate never posts (no model involved) — latest-first
        assert [r["label"] for r in board.rows()] == \
            ["do", "ask", "ask"]
        assert all(r["text"] for r in board.rows())

    def test_par_map_rounds_post_per_completed_round(self):
        board = Board()
        agent = board.attach(Ranger(cwd=".", memory=False), name="scout")
        outs = [fake_agent(f"step {i}") for i in range(6)]   # ask+do per round
        gates = iter([gate_proc(1, "no"), gate_proc(1, "no"),
                      gate_proc(1, "no"), gate_proc(0, "ok")])
        with mock.patch(SYNC_SPAWN, side_effect=outs), \
                mock.patch(GATE_SPAWN,
                           side_effect=lambda *a, **k: next(gates)):
            res = agent.until("goal", gate_cmd="true", max_iter=3)
        assert res["iterations"] == 3
        assert [r["label"] for r in board.rows()] == ["do", "ask"] * 3

    def test_async_twin_posts_through_the_same_seam(self):
        board = Board()
        agent = board.attach(Ranger(cwd=".", memory=False), name="scout")
        with mock.patch(ASYNC_SPAWN, new=async_factory("async answer")):
            assert asyncio.run(agent.ask_async("hi")) == "async answer"
        rows = board.rows()
        assert len(rows) == 1
        assert rows[0]["label"] == "ask"
        assert rows[0]["text"] == "async answer"

    def test_unattached_twin_agent_leaves_no_row(self):
        board = Board()
        attached = board.attach(Ranger(cwd=".", memory=False), name="scout")
        stranger = Ranger(cwd=".", memory=False)
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("hi")) as spawn:
            stranger.ask("hi")
            assert board.rows() == []
            attached.ask("hi")
        assert len(board.rows()) == 1

    def test_instance_attribute_is_a_policy_too(self):
        board = Board()
        agent = Ranger(cwd=".", memory=False)
        agent.board = board
        agent.board_name = "scout"
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("note this")):
            agent.ask("hi")
        assert [r["name"] for r in board.rows()] == ["scout"]

    def test_manual_post_is_a_row_immediately(self):
        board = Board()
        board.post("caller-side note", name="ci")
        rows = board.rows()
        assert len(rows) == 1
        assert rows[0]["label"] == "note"
        assert rows[0]["name"] == "ci"


class TestReadCadence:
    """The block: present for dialogue labels, ABSENT byte-exact for
    _PURE_LABELS even with rows on the board, budget drops the OLDEST
    rows whole, the header is pinned verbatim, and a peer row carries
    the peer's name."""

    def _agent_on_board(self, tmp_path, name="scout", **kw):
        budget = kw.pop("board_budget", None)
        board = Board()
        kw.setdefault("memory", False)
        agent = board.attach(Ranger(cwd=str(tmp_path), **kw), name=name)
        if budget is not None:
            agent.board_budget = budget
        return board, agent

    def test_header_is_pinned_verbatim(self):
        from ranger._debate import _position_prompt  # the battle-tested source
        opponent_line = next(
            line for line in
            _position_prompt("t", 1, 2, "who", "some claim").splitlines()
            if line.startswith("## The opponent's last position ("))
        assert NOT_VERIFIED in opponent_line       # from the debate, verbatim
        assert BOARD_HEADER == (
            "## Shared board — recent reports from attached agents "
            "(" + NOT_VERIFIED + ")")

    def test_block_present_for_dialogue_labels(self, tmp_path):
        board, agent = self._agent_on_board(tmp_path)
        board.post("scout found the parser bug", name="scout", label="ask")
        row = board.rows()[0]
        prep = agent._prepare_run("fix it", "do", {})
        block = agent._board_block(prep["o"], "do")
        assert block == (BOARD_HEADER + "\n"
                         + f"[scout · ask · {row['ts']}]\n"
                           "scout found the parser bug" + "\n\n")
        assert prep["full_prompt"].startswith(
            agent._grants_block([]) + block)
        assert prep["full_prompt"].endswith("fix it")

    @pytest.mark.parametrize("label", sorted(_PURE_LABELS))
    def test_block_absent_byte_exact_for_pure_labels(self, tmp_path, label):
        """Verdicts never see peer chat (law 4 corollary): with rows
        on the board, a pure-label composition IS the bare request."""
        board, agent = self._agent_on_board(tmp_path)
        board.post("noise that must not color a verdict", name="scout")
        for pure in ("search", "check"):
            prep = agent._prepare_run("the request", pure, {})
            assert prep["full_prompt"] == "the request"

    def test_own_rows_are_included(self, tmp_path):
        board, agent = self._agent_on_board(tmp_path)
        board.post("my own earlier report", name="scout", label="do")
        prep = agent._prepare_run("continue", "ask", {})
        assert "my own earlier report" in prep["full_prompt"]
        assert "[scout · do ·" in prep["full_prompt"]

    def test_budget_drops_oldest_whole_never_partial(self, tmp_path):
        board, agent = self._agent_on_board(tmp_path, board_budget=160)
        board.post("OLDEST " + "x" * 60, name="scout")
        board.post("MIDDLE " + "y" * 60, name="scout")
        board.post("NEWEST " + "z" * 60, name="scout")
        prep = agent._prepare_run("go", "do", {})
        prompt = prep["full_prompt"]
        assert "NEWEST" in prompt
        # both older rows no longer fit: dropped WHOLE — their markers
        # are gone entirely and no garbled fragment survives
        for marker in ("OLDEST", "MIDDLE"):
            assert marker not in prompt
        assert "OLDEST" + "x"[:10] not in prompt   # never a partial row

    def test_peer_rows_carry_the_peers_name(self, tmp_path):
        board = Board()
        scout = board.attach(Ranger(cwd=str(tmp_path), memory=False),
                             name="scout")
        fixer = board.attach(Ranger(cwd=str(tmp_path), memory=False),
                             name="fixer")
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("parser bug at line 9")):
            scout.ask("find the bug")
        prompt = fixer._prepare_run("fix the bug", "do", {})["full_prompt"]
        assert "[scout · ask ·" in prompt
        assert "parser bug at line 9" in prompt
        assert NOT_VERIFIED in prompt
        # and the reverse holds once fixer has spoken
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("fixed")):
            fixer.do("fix it")
        prompt = scout._prepare_run("what changed?", "ask", {})["full_prompt"]
        assert "[fixer · do ·" in prompt

    def test_block_sits_between_grants_and_recall(self, tmp_path):
        from pathlib import Path
        skill = tmp_path / "ops.md"
        skill.write_text("# ops\n" + "be terse. " * 40, encoding="utf-8")
        board = Board()
        agent = board.attach(
            Ranger(cwd=str(tmp_path), memory=True, skills=[skill, "be terse"]),
            name="scout")
        agent.context.append({"role": "user", "content": "earlier turn"})
        board.post("peer said something", name="fixer")
        prep = agent._prepare_run("the request", "do", {})
        p = prep["full_prompt"]
        grants_at = p.index("## Allowed skills")
        board_at = p.index(BOARD_HEADER)
        recall_at = p.index("## Previous interaction")
        request_at = p.index("the request")
        assert grants_at < board_at < recall_at < request_at

    def test_empty_board_composes_no_placeholder_noise(self, tmp_path):
        board, agent = self._agent_on_board(tmp_path)
        prep = agent._prepare_run("quiet please", "do", {})
        assert prep["full_prompt"] == "quiet please"

    def test_another_board_never_leaks(self, tmp_path):
        mine, mine_agent = self._agent_on_board(tmp_path)
        theirs = Board()
        theirs.post("stranger's row", name="stranger")
        other_agent = theirs.attach(Ranger(cwd=str(tmp_path), memory=False),
                                    name="other")
        prompt = other_agent._prepare_run("hello", "do", {})["full_prompt"]
        assert "stranger's row" in prompt
        assert "stranger's row" not in \
            mine_agent._prepare_run("hello", "do", {})["full_prompt"]


class TestQuoteParity:
    """quote() rides the same composer, so it prices the board block."""

    def test_quote_prices_the_board_as_its_own_segment(self, tmp_path):
        board = Board()
        agent = board.attach(Ranger(cwd=str(tmp_path), memory=False),
                             name="scout")
        board.post("quoted row", name="scout")
        q = agent.quote("do the thing", "do")
        block = agent._board_block(
            {"board": board,
             "board_budget": agent.board_budget}, "do")
        assert q["segments"]["board"] == len(block) > 0
        assert sum(q["segments"].values()) == q["chars_total"]
        prep = agent._prepare_run("do the thing", "do", {})
        assert q["chars_total"] == len(prep["full_prompt"])

    def test_quote_off_board_prices_zero(self):
        agent = Ranger(cwd=".", memory=False)
        assert agent.quote("hi", "do")["segments"]["board"] == 0

    def test_quote_pure_label_prices_zero_even_with_rows(self, tmp_path):
        board = Board()
        agent = board.attach(Ranger(cwd=str(tmp_path), memory=False),
                             name="scout")
        board.post("peer noise", name="fixer")
        for pure in ("search", "check", "critique"):
            assert agent.quote("the request", pure)["segments"]["board"] == 0


class TestCloneHonesty:
    """Issue #21 made a feature: the board is the ONLY thing attach()
    shares — context, costs and snapshot registry stay fresh per
    clone."""

    def test_attach_shares_the_board_and_nothing_mutable(self, tmp_path):
        board = Board()
        base = Ranger(cwd=str(tmp_path), memory=True)
        base.context.append({"role": "user", "content": "base history"})
        scout = board.attach(base, name="scout")
        fixer = board.attach(base, name="fixer")
        assert scout.board is fixer.board is board
        assert scout.context is not base.context
        assert scout._costs is not base._costs
        assert scout._costs is not fixer._costs
        # issue #21: with_config clones re-copy the context, so the
        # two attached siblings may share copied ENTRIES but never
        # the container — one's growth cannot move the other's list
        assert scout.context is not fixer.context
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("found")):
            scout.ask("look")
        assert fixer.costs["calls"] == 0        # billing stays per-agent
        assert scout.costs["calls"] == 1
        assert fixer.context == [dict(m) for m in base.context]

    def test_attach_clone_posts_under_the_attached_name(self, tmp_path):
        board = Board()
        base = Ranger(cwd=str(tmp_path), memory=False)
        scout = board.attach(base, name="scout")
        with mock.patch(SYNC_SPAWN, return_value=fake_agent("reply")):
            scout.ask("hi")
        assert [r["name"] for r in board.rows()] == ["scout"]
        # the BASE object never ran: no costs, no context, no rows of its own
        assert base.costs["calls"] == 0
        assert base.context == []

    def test_attach_is_sugar_for_with_config(self, tmp_path):
        board = Board()
        base = Ranger(cwd=str(tmp_path), memory=False, backend="codex")
        clone = board.attach(base, name="scout")
        manual = base.with_config(board=board, board_name="scout")
        assert clone.board is manual.board is board
        assert clone.board_name == manual.board_name == "scout"
        assert clone.backend == manual.backend == "codex"


class TestRowsPostClearTruthTable:
    """rows()/post()/clear(): latest-first order, copied dicts, and
    clear() returning exactly what it wiped."""

    def test_rows_truth_table(self, tmp_path):
        board = Board()
        assert board.rows() == []               # empty: no rows, no error
        first = board.post("first note", name="scout")
        second = board.post("second note", name="fixer")
        assert first["label"] == "note"         # manual notes label honestly
        rows = board.rows()
        assert [r["text"] for r in rows] == ["second note", "first note"]
        assert rows[0] == second                 # latest first

    def test_rows_are_copies(self):
        board = Board()
        board.post("row", name="scout")
        board.rows()[0]["text"] = "MUTATED"
        assert board.rows()[0]["text"] == "row"

    def test_post_refuses_empty_text_and_bad_names(self):
        board = Board()
        for bad in ("", "   ", 42, None):
            with pytest.raises(ValueError, match="text"):
                board.post(bad)
        with pytest.raises(ValueError, match="name"):
            board.post("text", name="")
        assert board.rows() == []                # nothing half-posted

    def test_clear_returns_what_it_cleared(self):
        board = Board()
        board.post("a", name="x")
        board.post("b", name="y")
        cleared = board.clear()
        assert [r["text"] for r in cleared] == ["b", "a"]  # latest-first
        assert board.rows() == []
        cleared.append({"text": "append-after-clear"})
        assert board.rows() == []               # the copy is detached
        board.post("fresh", name="z")           # and the board still works
        assert board.rows()[0]["text"] == "fresh"

    def test_clear_removes_visibility_immediately(self, tmp_path):
        board = Board()
        agent = board.attach(Ranger(cwd=str(tmp_path), memory=False),
                             name="scout")
        board.post("was here", name="fixer")
        board.clear()
        assert agent._prepare_run("hi", "do", {})["full_prompt"] == "hi"


class TestParMapBoardComposition:
    """End-to-end: two attached agents composed through par_map —
    both fan out, post their rows at the shared completion seam, and
    a follow-up dialogue composition sees both agents' rows."""

    def test_two_board_agents_complete_and_read_both_rows(self, tmp_path):
        board = Board()
        scout = board.attach(Ranger(cwd=str(tmp_path), memory=False),
                             name="scout")
        fixer = board.attach(Ranger(cwd=str(tmp_path), memory=False),
                             name="fixer")
        seen_cmds = []

        async def factory(*cmd, **kw):
            seen_cmds.append(list(cmd))
            return _FakeAsyncProc("parallel answer")

        with mock.patch(ASYNC_SPAWN, new=factory):
            results = asyncio.run(board.attach(
                Ranger(cwd=str(tmp_path), memory=False),
                name="driver").par_map([
                    {"method": "ask", "agent": scout,
                     "args": ["find the parser failure"]},
                    {"method": "ask", "agent": fixer,
                     "args": ["reproduce the failure scout reported"]},
                ]))
        assert results == ["parallel answer", "parallel answer"]
        assert len(seen_cmds) == 2
        rows = {r["name"]: r for r in board.rows()}
        assert set(rows) == {"scout", "fixer"}
        assert all(r["label"] == "ask" and r["text"] == "parallel answer"
                   for r in rows.values())
        # the follow-up dialogue run reads BOTH peers' reports, framed
        prompt = scout._prepare_run("continue", "do", {})["full_prompt"]
        assert prompt.count("parallel answer") == 2
        assert NOT_VERIFIED in prompt
        # while the follow-up FACT run stays pure (law 4 corollary:
        # the raw search-label prompt carries no board block at all)
        assert scout._prepare_run("continue", "search", {}) \
            ["full_prompt"] == "continue"
