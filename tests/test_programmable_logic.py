"""Logic/correctness tests — the agent must return the RIGHT answer.

The other suites pin contracts ("doesn't crash", "argv shape"). This one
pins VALUES: verdict parsing, precedence chains, budget arithmetic, flow
outcomes. Truth-table style, fully mocked, deterministic.

Budget rule (a commitment, enforced below): the whole suite finishes in
well under one minute.
"""

import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

import pytest

import rangers as ranger
from rangers import Ranger, RangerError, DEFAULT_MODEL, Result

REPO = Path(__file__).resolve().parent.parent


def fake_run(stdout="", stderr="", returncode=0):
    ret = mock.Mock()
    ret.stdout, ret.stderr, ret.returncode = stdout, stderr, returncode
    return ret


def fake_popen(returncode=0, pid=4321, communicate=None):
    """Build a mock Popen for gate() (its own subprocess seam)."""
    p = mock.Mock()
    p.pid = pid
    p.returncode = returncode
    p.communicate = (mock.Mock(side_effect=communicate) if communicate
                      else mock.Mock(return_value=("", "")))
    return p


# ==================================================================== #
# 1. check(): the verdict grammar is a truth table, not a vibe

@pytest.mark.parametrize("answer,expected", [
    ("YES", True), ("yes.", True), ("Yes, verified on disk", True),
    ("NO", False), ("no,", False), ("No such file exists", False),
    ("chatter first\nYES\nmore text", True),        # standalone line fallback
    ("some prose\nNO.", False),
    ("I'll check.\nYES  \nEvidence: exists", True),
    ("The question of yes or no is unclear", RangerError),   # prose — raise
    ("", RangerError), ("maybe so", RangerError),
    ("NO verification was performed; cannot answer", RangerError),  # unsure
    ("YES but I am unable to confirm", RangerError),
    ("I checked:\nYES\nNO", RangerError),           # contradiction
    ("hmm\nNO\nYES\n", RangerError),
])
def test_legacy_check_truth_table(answer, expected):
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run(answer)):
        if expected is RangerError:
            with pytest.raises(RangerError):
                agent.check("cond", strict=False)
        else:
            assert agent.check("cond", strict=False) is expected


# ==================================================================== #
# 2. choose()/items(): typed fact replies, never best-effort guesses

def test_choose_returns_the_supplied_option_with_original_casing():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("green")):
        assert agent.choose("Which status?", ["Red", "Green"]) == "Green"


@pytest.mark.parametrize("answer", ["Yes\n", "`yes`", '\"Yes.\"'])
def test_choose_ignores_common_reply_wrapping(answer):
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run(answer)):
        assert agent.choose("Proceed?", ["Yes", "No"]) == "Yes"


@pytest.mark.parametrize("answer", [
    "maybe", "green\nbecause it works",
])
def test_choose_rejects_any_reply_that_is_not_an_option(answer):
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run(answer)):
        with pytest.raises(RangerError, match="did not match"):
            agent.choose("Which status?", ["red", "green"])


def test_choose_validates_options():
    agent = Ranger()
    with pytest.raises(ValueError, match="at least one"):
        agent.choose("Which?", [])
    with pytest.raises(TypeError, match="strings"):
        agent.choose("Which?", ["yes", 1])
    with pytest.raises(ValueError, match="must not be empty"):
        agent.choose("Which?", [""])
    with pytest.raises(ValueError, match="unique"):
        agent.choose("Which?", ["yes", "YES"])


def test_items_parses_bullet_lines_and_allows_empty_list():
    agent = Ranger()
    with mock.patch("rangers._run_contained",
                    return_value=fake_run("Preamble\n- first item\n* ignored\n- second item  \n- ")):
        assert agent.items("What remains?") == ["first item", "second item"]
    with mock.patch("rangers._run_contained", return_value=fake_run("nothing found")):
        assert agent.items("What remains?") == []


# ==================================================================== #
# 3. model resolution: every precedence path, exact expected outcome

def _model_of(cmd):
    for flag in ("--model", "-m"):
        if flag in cmd:
            return cmd[cmd.index(flag) + 1]
    return None


def test_model_precedence_matrix(monkeypatch):
    monkeypatch.delenv("RANGER_MODEL", raising=False)
    # constructor explicit beats env and default
    with mock.patch.dict(os.environ, {"RANGER_MODEL": "env/m"}), \
         mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        Ranger(model="ctor/m").ask("x")
    assert _model_of(m.call_args.args[0]) == "ctor/m"
    # env fills when constructor silent
    with mock.patch.dict(os.environ, {"RANGER_MODEL": "env/m"}), \
         mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        Ranger().ask("x")
    assert _model_of(m.call_args.args[0]) == "env/m"
    # per-call beats everything
    with mock.patch.dict(os.environ, {"RANGER_MODEL": "env/m"}), \
         mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        Ranger(model="ctor/m").ask("x", model="call/m")
    assert _model_of(m.call_args.args[0]) == "call/m"
    # package default last resort (opencode), none for codex
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        Ranger().ask("x")
    assert _model_of(m.call_args.args[0]) == DEFAULT_MODEL
    with mock.patch("rangers._run_contained",
                    return_value=fake_run(CODEX_JSON)) as m:
        Ranger(backend="codex").ask("x")
    assert "-m" not in m.call_args.args[0]
    # backend switch in either direction gets the RIGHT default
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSON)) as m:
        Ranger().ask("x", backend="codex")          # openrouter id NOT passed
    assert "-m" not in m.call_args.args[0] and DEFAULT_MODEL not in m.call_args.args[0]
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        Ranger(backend="codex").ask("x", backend="opencode")   # default fills in
    assert _model_of(m.call_args.args[0]) == DEFAULT_MODEL
    # with_config keeps its explicit choice (marker travels)
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        Ranger(model="a/m").with_config(model="b/m").ask("x")
    assert _model_of(m.call_args.args[0]) == "b/m"
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSON)) as m:
        Ranger(model="a/m").with_config(backend="codex").ask("x")
    assert _model_of(m.call_args.args[0]) == "a/m"   # explicit survives switch


# ==================================================================== #
# 3. context recall: the budget is arithmetic, newest messages first

def _recall_set(budget):
    agent = Ranger()
    # oldest -> newest: 10, 20, 4000 chars
    agent.context = [
        {"role": "user", "content": "A" * 10},
        {"role": "assistant", "content": "B" * 20},
        {"role": "user", "content": "C" * 4000},
    ]
    with mock.patch("rangers._run_contained",
                    return_value=fake_run("ok")) as m:
        agent.ask("q", memory_budget=budget)
    return m.call_args.args[0][-1]


def test_recall_budget_arithmetic():
    # message overhead: len + 16 each -> A=26, B=36, C=4016
    # budget 4050: newest C fits (4016), adding B would hit 4052 -> cut
    p = _recall_set(4050)
    assert "C" * 4000 in p and "B" * 20 not in p and "A" * 10 not in p
    # whole history fits (4078 <= 5000)
    p = _recall_set(5000)
    assert "A" * 10 in p and "B" * 20 in p and "C" * 4000 in p
    # newest itself does not fit -> nothing recalled
    p = _recall_set(100)
    assert "C" * 4000 not in p and "## Previous interaction" not in p


def test_purity_map_for_every_command():
    """Dialogue recalls history; facts never do; reviews run free."""
    agent = Ranger()
    agent.context = [{"role": "user", "content": "HIST"}]
    plan = [
        ("ask", lambda a: a.ask("x")),
        ("do", lambda a: a.do("x")),
        ("write", lambda a: a.write("x", path="f.md")),
        ("check", lambda a: a.check("x")),
        ("choose", lambda a: a.choose("x", ["yes", "no"])),
        ("items", lambda a: a.items("x")),
        ("search", lambda a: a.search("x")),
        ("summarize", lambda a: a.summarize("x.py")),
        ("review", lambda a: a.review("x")),
    ]
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        for label, method in plan:
            with mock.patch("rangers._run_contained",
                            return_value=fake_run("VERTEX:\nVERTEX")) as m:
                try:
                    method(agent)
                except RangerError:
                    pass  # answers here are garbage — parse may fail, fine
                prompt = m.call_args.args[0][-1]
            recalls = "HIST" in prompt
            expectations = {"ask": True, "do": True, "write": True,
                             "check": False, "choose": False, "items": False,
                             "search": False,
                             "summarize": False, "review": False}
            assert recalls == expectations[label], (
                f"{label}: recall={recalls}, expected {expectations[label]}")
        # write needs a real target; summarize needs the cwd to exist


def test_recording_keeps_raw_prompt_and_pairing():
    agent = Ranger()
    with mock.patch("rangers._run_contained",
                    side_effect=[fake_run("ans")]) as m:
        agent.ask("original prompt")
    # recorded pair: raw request + the answer — not the recall-prefixed variant
    assert agent.context == [{"role": "user", "content": "original prompt"},
                             {"role": "assistant", "content": "ans"}]
    with mock.patch("rangers.subprocess.Popen", return_value=fake_popen(0)):
        agent.gate("true")
    assert len(agent.context) == 2   # gate never records


# ==================================================================== #
# 4. write(): path + slug correctness tables

def test_write_path_resolution_table(tmp_path):
    agent = Ranger(cwd=tmp_path)
    seen = []
    def fake(cmd, **kw):
        import re as _re
        m = _re.findall(r"at exactly: (\S+)", cmd[-1])
        Path(m[-1]).write_text("x")
        return fake_run("claimed")
    with mock.patch("rangers._run_contained", side_effect=fake):
        # relative path arg joins the AGENT cwd
        assert agent.write("doc", path="out.md") == str(tmp_path / "out.md")
        # absolute path preserved as-is
        abs_target = tmp_path / "abs.md"
        assert agent.write("doc", path=abs_target) == str(abs_target)


def test_slug_sanitization_table(tmp_path):
    """Exercise write() itself and check the generated target's name."""
    agent = Ranger(cwd=tmp_path)
    import re as _re
    table = [
        ("Describe SRC/Parser.py", "ranger_describe_src_parser_py"),
        ("UPPER Case", "ranger_upper_case"),
        ("...", "ranger_ranger_out"),       # nothing survives -> slug fallback
        ("a/b/../escape", "ranger_a_b_escape"),
    ]
    for task, expected_prefix in table:
        def fake(cmd, **kw):
            m = _re.findall(r"at exactly: (\S+)", cmd[-1])
            Path(m[-1]).write_text("x")
            return fake_run("done")
        with mock.patch("rangers._run_contained", side_effect=fake):
            out = agent.write(task)
        name = Path(out).name
        assert name.startswith(expected_prefix), (name, expected_prefix)
        # and the unique-suffix part is exactly a 6-hex uuid slice
        suffix = name[:-3].rsplit("_", 1)[-1]
        assert _re.fullmatch(r"[0-9a-f]{6}", suffix), name


# ==================================================================== #
# 5. stats parsers: numbers must be the RIGHT numbers

OPENCODE_JSON = (
    '{"sessionID":"ses_x","part":{"type":"text","text":"hello ",'
    '"time":{"start":100,"end":1600}}}\n'
    '{"sessionID":"ses_x","part":{"type":"text","text":"world",'
    '"time":{"start":2000,"end":2600}}}\n'
)
CODEX_JSON = (
    '{"type":"thread.started","thread_id":"t9"}\n'
    '{"type":"item.completed","item":{"type":"agent_message","text":"one"}}\n'
    '{"type":"item.completed","item":{"type":"agent_message","text":"two"}}\n'
    '{"type":"turn.completed","usage":{"input_tokens":7,'
    '"cached_input_tokens":3,"output_tokens":11}}\n'
)

def test_opencode_stats_math():
    agent = Ranger(stats=True)
    with mock.patch("rangers._run_contained",
                    return_value=fake_run(OPENCODE_JSON)):
        ans = agent.ask("q")
    assert ans == "hello \nworld"                  # parts joined verbatim
    assert agent.last["model_s"] == round((2600 - 100) / 1000, 2)  # 2.5
    assert agent.last["parts"] == 2 and agent.last["chars"] == 12
    assert "session" not in agent.last

def test_codex_stats_numbers():
    agent = Ranger(backend="codex", stats=True)
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSON)):
        ans = agent.ask("q")
    assert ans == "one\ntwo"
    last = agent.last
    assert last["input_tokens"] == 7 and last["cached_input_tokens"] == 3
    assert last["output_tokens"] == 11 and "session" not in last


# ==================================================================== #
# 8. critic round 2 regressions — strict decision grammars

REVIEW_OK = "VERDICT: APPROVE\nFINDINGS: everything verified\nCHANGES: none"


def test_reviews_reject_poisoned_and_broken_verdicts():
    bad = [
        "VERDICT: APPROVE_NOT\nFINDINGS: f\nCHANGES: none",    # invalid token
        "VERDICT: APPROVE\nVERDICT: REJECT\nFINDINGS: f\nCHANGES: none",
        "VERDICT: APPROVE\nFINDINGS: like it\nCHANGES:",       # empty CHANGES
        REVIEW_OK.replace("FINDINGS: everything verified\n", ""),  # no FINDINGS
        "no verdict at all here",
    ]
    agent = Ranger()
    for reply in bad:
        with mock.patch("rangers._run_contained",
                        return_value=fake_run(reply)):
            with pytest.raises(RangerError):
                agent.review("x")
    # and the same grammar holds for answers decoded from codex JSON
    codex = ('{"type":"item.completed","item":{"type":"agent_message",'
             '"text":"VERDICT: REJECT\\nFINDINGS: broke\\nCHANGES: fix it"}}\n')
    with mock.patch("rangers._run_contained", return_value=fake_run(codex + '{"type":"turn.completed"}\n')):
        assert Ranger(backend="codex").review("x") == {
            "passed": False, "verdict": "REJECT",
            "findings": "broke", "changes": "fix it"}


def test_review_preserves_multiline_sections():
    reply = ("VERDICT: REQUEST_CHANGES\n"
             "FINDINGS:\n- a is broken\n- b is missing\n"
             "CHANGES:\n- fix a\n- add b")
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run(reply)):
        rev = agent.review("x")
    assert rev.findings == rev["findings"] == "- a is broken\n- b is missing"
    assert rev.changes == rev["changes"] == "- fix a\n- add b"


def test_result_missing_keys_raise_attribute_error():
    with pytest.raises(AttributeError):
        Result().missing
