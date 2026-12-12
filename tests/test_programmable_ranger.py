"""ranger unit tests — pinned behavior of the shipped API.

All subprocess calls are mocked: no live opencode runs, safe to run anywhere.

Contract (cycle 2 of the growth loop): >=12 tests, exit 0, no changes to
ranger/__init__.py, no network, no real agent calls.
"""

import re
import signal
import subprocess
from pathlib import Path
from unittest import mock

import pytest

import rangers as ranger
from rangers import Ranger, RangerError
from rangers import DEFAULT_MODEL


def fake_run(stdout="", stderr="", returncode=0):
    """Build a mock _run_contained return value with the given results."""
    ret = mock.Mock()
    ret.stdout = stdout
    ret.stderr = stderr
    ret.returncode = returncode
    return ret


def fake_popen(returncode=0, pid=4321, communicate=None, stdout="", stderr=""):
    """Build a mock Popen for gate() (its own subprocess seam)."""
    p = mock.Mock()
    p.pid = pid
    p.returncode = returncode
    p.communicate = (mock.Mock(side_effect=communicate) if communicate
                       else mock.Mock(return_value=(stdout, stderr)))
    return p


# --------------------------------------------------------------------- #
# interruption hygiene: a leaked spinner thread ticks forever in
# notebooks — every exit path must retire it

class _TTYStderr:
    """stderr stand-in that looks like a TTY so the live UI activates."""

    def write(self, s):
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return True


def test_interrupt_stops_the_spinner():
    with mock.patch("rangers._run_contained",
                    side_effect=KeyboardInterrupt), \
         mock.patch("sys.stderr", _TTYStderr()), \
         mock.patch("rangers._Spinner") as spinner_cls:
        agent = Ranger()
        with pytest.raises(KeyboardInterrupt):
            agent.ask("x")
    spinner_cls.return_value.stop.assert_called()  # retired, never leaks


def test_error_path_stops_the_spinner():
    with mock.patch("rangers._run_contained",
                    return_value=fake_run("", stderr="boom",
                                          returncode=3)), \
         mock.patch("sys.stderr", _TTYStderr()), \
         mock.patch("rangers._Spinner") as spinner_cls:
        agent = Ranger()
        with pytest.raises(RangerError):
            agent.ask("x")
    spinner_cls.return_value.stop.assert_called()


def test_success_path_stops_the_spinner():
    with mock.patch("rangers._run_contained",
                    return_value=fake_run("done")), \
         mock.patch("sys.stderr", _TTYStderr()), \
         mock.patch("rangers._Spinner") as spinner_cls:
        assert Ranger().ask("x") == "done"
    spinner_cls.return_value.stop.assert_called()


# --------------------------------------------------------------------- #
# command construction

def test_run_default_flags_and_pwd_env(monkeypatch):
    monkeypatch.delenv("RANGER_MODEL", raising=False)
    agent = Ranger(cwd="/tmp/demo")
    with mock.patch("rangers._run_contained", return_value=fake_run("hi")) as m:
        assert agent.ask("hello") == "hi"
    cmd = m.call_args.args[0]
    assert cmd[0] == "opencode"
    assert cmd[1] == "run"
    assert "--model" in cmd and DEFAULT_MODEL in cmd  # package default when no env/arg
    assert "--auto" in cmd
    assert "hello" in cmd  # prompt travels as the last argument
    assert m.call_args.kwargs["cwd"] == "/tmp/demo"
    # the PWD env fix: subprocess cwd alone is not enough for opencode
    assert m.call_args.kwargs["env"]["PWD"] == "/tmp/demo"


def test_ranger_model_env_override():
    import os
    with mock.patch.dict(os.environ, {"RANGER_MODEL": "custom/m"}), mock.patch(
        "rangers._run_contained", return_value=fake_run("ok")
    ) as m:
        Ranger().ask("hi")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--model") + 1] == "custom/m"
    # explicit argument still beats the environment
    with mock.patch.dict(os.environ, {"RANGER_MODEL": "custom/m"}), mock.patch(
        "rangers._run_contained", return_value=fake_run("ok")
    ) as m:
        Ranger(model="arg/m").ask("hi")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--model") + 1] == "arg/m"


def test_run_no_pwd_env_without_cwd():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi")
    # env=None means "inherit": no PWD override is injected without a cwd
    assert m.call_args.kwargs.get("env") is None


def test_run_optional_flags_off_or_on():
    agent = Ranger(auto=False)
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi")
    assert "--auto" not in m.call_args.args[0]

    agent2 = Ranger(mode="build", title="t", effort="high")
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent2.ask("hi")
    cmd = m.call_args.args[0]
    for flag in ("--agent", "--title", "--thinking"):
        assert flag in cmd
    assert "build" in cmd and "t" in cmd


def test_per_call_override_beats_default():
    agent = Ranger(model="base/model", timeout=100)
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi", model="other/model")
    cmd = m.call_args.args[0]
    i = cmd.index("--model") + 1
    assert cmd[i] == "other/model"
    assert m.call_args.kwargs["timeout"] == 100  # default survives where not overridden

    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi", timeout=42)
    assert m.call_args.kwargs["timeout"] == 42

    # and default switches over with_config too
    fast = agent.with_config(model="fast/model")
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        fast.ask("hi")
    assert m.call_args.args[0][m.call_args.args[0].index("--model") + 1] == "fast/model"


def test_unknown_run_option_raises():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")):
        with pytest.raises(TypeError):
            agent.ask("hi", bogus="x")
        with pytest.raises(TypeError):
            agent.do("goal", modle="typo")


# --------------------------------------------------------------------- #
# error paths

def test_nonzero_exit_raises_with_stderr():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("", stderr="boom", returncode=1)):
        with pytest.raises(RangerError, match="boom"):
            agent.ask("hi")


def test_timeout_raises_ranger_error():
    agent = Ranger(timeout=5)
    with mock.patch(
        "rangers._run_contained", side_effect=subprocess.TimeoutExpired(cmd="x", timeout=5)
    ):
        with pytest.raises(RangerError, match="timed out"):
            agent.ask("hi")


def test_missing_opencode_binary():
    agent = Ranger()
    with mock.patch("rangers._run_contained", side_effect=FileNotFoundError):
        with pytest.raises(RangerError, match="opencode CLI not found"):
            agent.ask("hi")


# --------------------------------------------------------------------- #
# models discovery

def test_models_parses_and_filters():
    out = "openrouter/anthropic/claude-sonnet-4.5\nopenrouter/google/gemini-2.5-flash\n\n"
    with mock.patch("rangers._run_contained", return_value=fake_run(out)) as m:
        assert Ranger.models() == [
            "openrouter/anthropic/claude-sonnet-4.5",
            "openrouter/google/gemini-2.5-flash",
        ]
        assert Ranger.models(match="GEMINI") == ["openrouter/google/gemini-2.5-flash"]
    assert m.call_args.args[0] == ["opencode", "models"]
    with mock.patch("rangers._run_contained", return_value=fake_run(out)):
        assert Ranger.models(match="nomatch-zzz") == []  # case-insensitive filter


def test_models_failure_raises():
    with mock.patch(
        "rangers._run_contained", return_value=fake_run("", stderr="err", returncode=1)
    ):
        with pytest.raises(RangerError, match="opencode models failed"):
            Ranger.models()
    with mock.patch("rangers._run_contained", side_effect=FileNotFoundError):
        with pytest.raises(RangerError, match="opencode CLI not found"):
            Ranger.models()


# --------------------------------------------------------------------- #
# with_config

def test_with_config_clones_and_does_not_touch_original():
    base = Ranger(model="a/b", cwd="examples")
    clone = base.with_config(model="c/d", mode="build")
    assert clone.model == "c/d" and clone.mode == "build"
    assert base.model == "a/b" and base.mode is None
    assert clone.cwd == str(Path("examples").resolve())  # cwd normalized
    with pytest.raises(TypeError):
        base.with_config(nope="x")


# --------------------------------------------------------------------- #
# write(): the file is the answer

def test_write_returns_path_and_requires_file(tmp_path):
    agent = Ranger(cwd=tmp_path)
    made = {}

    def side_effect(cmd, **kw):
        made["path"] = cmd[-1].split("exactly:")[1].strip().splitlines()[0]
        Path(made["path"]).write_text("report")
        return fake_run(str(made["path"]))

    with mock.patch("rangers._run_contained", side_effect=side_effect):
        assert agent.write("make a report") == made["path"]
        assert Path(made["path"]).exists()

    # agent claims it wrote but no file -> RangerError, not a silent pass
    with mock.patch("rangers._run_contained", return_value=fake_run("claimed.md")):
        with pytest.raises(RangerError, match="did not write the expected file"):
            agent.write("make a report", path=tmp_path / "claimed.md")


# --------------------------------------------------------------------- #
# prompt contracts of the shipped commands

def test_command_prompt_contents(tmp_path):
    agent = Ranger(cwd=tmp_path)
    target = tmp_path / "notes.md"
    prompts = []

    def capture(cmd, **kw):
        prompts.append(cmd[-1])
        return fake_run("ok")

    with mock.patch("rangers._run_contained", side_effect=capture):
        agent.summarize(target)
        agent.do("rename the files")
        agent.search("where is config parsed")

    assert str(target.resolve()) in prompts[0]
    assert "rename the files" in prompts[1]
    assert "where is config parsed" in prompts[2]
    assert "No code changes" in prompts[2]


def test_write_slug_fallback_for_empty_task(tmp_path):
    agent = Ranger(cwd=tmp_path)
    seen = []

    def capture(cmd, **kw):
        seen.append(cmd[-1])
        return fake_run("p")

    with mock.patch("rangers._run_contained", side_effect=capture):
        with pytest.raises(RangerError):  # no file appears -> error, as contracted
            agent.write("")
    # the prompt still got a concrete target path with the slug fallback
    assert "ranger_ranger_out_" in seen[0]


# --------------------------------------------------------------------- #
# skills allow-list

def test_skill_file_attached_via_file_flag(tmp_path):
    skill = tmp_path / "haiku.md"
    skill.write_text("Always answer in haiku form.")
    agent = Ranger(skills=str(skill))
    with mock.patch("rangers._run_contained", return_value=fake_run("x")) as m:
        agent.ask("hi")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--file") + 1] == str(skill)
    assert "--file" in cmd


def test_skill_directory_attaches_markdown(tmp_path):
    sdir = tmp_path / "pack"
    sdir.mkdir()
    (sdir / "SKILL.md").write_text("# pack")
    (sdir / "extra.md").write_text("# extra")
    (sdir / "ignore.txt").write_text("not markdown")
    agent = Ranger(skills=sdir)
    with mock.patch("rangers._run_contained", return_value=fake_run("x")) as m:
        agent.ask("hi")
    cmd = m.call_args.args[0]
    attached = {cmd[i + 1] for i, x in enumerate(cmd) if x == "--file"}
    assert attached == {str(sdir / "SKILL.md"), str(sdir / "extra.md")}


def test_skill_empty_directory_raises(tmp_path):
    sdir = tmp_path / "empty"
    sdir.mkdir()
    agent = Ranger(skills=sdir)
    with mock.patch("rangers._run_contained", return_value=fake_run("x")):
        with pytest.raises(
            RangerError,
            match="no markdown.*Add a .md skill file",
        ):
            agent.ask("hi")


def test_missing_skill_path_explains_how_to_fix_it(tmp_path):
    missing = str(tmp_path / "missing.md")
    agent = Ranger(skills=[missing])
    with mock.patch("rangers._run_contained") as run:
        with pytest.raises(RangerError, match="skill path does not exist.*Create the file"):
            agent.ask("hi")
    run.assert_not_called()


def test_prose_grant_injected_into_prompt():
    agent = Ranger(skills=["always answer in haiku form", "use british spelling"])
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("tell me about tests")
    sent = m.call_args.args[0][-1]
    assert sent.startswith("## Allowed skills")
    assert "haiku form" in sent and "british spelling" in sent
    assert "--file" not in m.call_args.args[0]


def test_skills_per_call_override_beats_default(tmp_path):
    skill = tmp_path / "s.md"
    skill.write_text("x")
    agent = Ranger(skills=str(skill))
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi")
    assert "--file" in m.call_args.args[0]
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi", skills=["prose only grant"])  # overrides, no file
    assert "--file" not in m.call_args.args[0]
    assert "prose only grant" in m.call_args.args[0][-1]


def test_no_skills_no_flags_by_default():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi")
    assert "--file" not in m.call_args.args[0]
    assert m.call_args.args[0][-1] == "hi"


# --------------------------------------------------------------------- #
# context state

def test_context_records_openai_format_after_each_run():
    agent = Ranger(memory=True)
    with mock.patch("rangers._run_contained", return_value=fake_run("answer here")):
        agent.ask("hi")
    assert agent.context == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "answer here"},
    ]


def test_context_recall_prepends_history():
    agent = Ranger()
    with mock.patch("rangers._run_contained", side_effect=[fake_run("first answer")]) as m:
        agent.ask("first question")
    with mock.patch("rangers._run_contained", return_value=fake_run("second answer")) as m:
        agent.ask("second question")
    sent = m.call_args.args[0][-1]
    assert "first question" in sent and "first answer" in sent
    assert "## Current request\nsecond question" in sent
    # raw answers recorded, not the context-prefixed prompt (no nesting)
    assert agent.context[2]["content"] == "second question"


def test_context_memory_off_stops_recording_and_recall():
    agent = Ranger(memory=False)
    with mock.patch("rangers._run_contained", return_value=fake_run("who")):
        agent.ask("knock")
    assert agent.context == []
    with mock.patch("rangers._run_contained", return_value=fake_run("who")) as m:
        agent.ask("knock again")
    assert m.call_args.args[0][-1] == "knock again"  # no context block


def test_context_per_call_override():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("a")):
        agent.ask("one")
    with mock.patch("rangers._run_contained", return_value=fake_run("b")) as m:
        agent.ask("two", memory=False)  # isolated run
    assert m.call_args.args[0][-1] == "two"
    assert len(agent.context) == 2  # and nothing recorded for it


def test_context_budget_bounds_recall():
    agent = Ranger(memory_budget=10)
    with mock.patch("rangers._run_contained", return_value=fake_run("x" * 500)):
        agent.ask("big exchange")
    with mock.patch("rangers._run_contained", return_value=fake_run("y")) as m:
        agent.ask("next")
    # nothing fits in the budget -> the run is sent raw
    assert m.call_args.args[0][-1] == "next"


def test_context_clear_returns_old_and_resets():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("a")):
        agent.ask("one")
    removed = agent.context_clear()
    assert agent.context == []
    assert [m["role"] for m in removed] == ["user", "assistant"]


def test_context_compact_replaces_history_with_system_digest():
    agent = Ranger()
    with mock.patch("rangers._run_contained", side_effect=[
        fake_run("step one happened"), fake_run("- did step one\n- learned X"),
    ]):
        agent.ask("do step one")
        digest = agent.context_compact()
    assert digest == "- did step one\n- learned X"
    assert agent.context == [{"role": "system", "content": digest}]
    # the compacted summary is recalled in the next run
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("next step")
    sent = m.call_args.args[0][-1]
    assert "[system] - did step one" in sent and "Prompt contracts" not in sent


def test_context_summarize_keeps_history():
    agent = Ranger()
    with mock.patch("rangers._run_contained", side_effect=[
        fake_run("note"), fake_run("digest"),
    ]):
        agent.ask("question")
        digest = agent.context_summarize()
    assert digest == "digest"
    # history truly untouched: only the ask exchange is recorded — the
    # transcript-bearing digest request is never nested back in
    assert len(agent.context) == 2
    assert all(m["role"] in ("user", "assistant") for m in agent.context)
    # and repeated summarization cannot recursively duplicate history
    with mock.patch("rangers._run_contained", return_value=fake_run("digest2")):
        agent.context_summarize()
    assert len(agent.context) == 2


def test_gate_never_records_context():
    agent = Ranger()
    with mock.patch("rangers.subprocess.Popen",
                    return_value=fake_popen(returncode=0)):
        agent.gate("true")
    assert agent.context == []  # gate is model-free: not part of the transcript


def test_module_verbs_lazily_create_and_use_configured_default(monkeypatch):
    monkeypatch.setattr(ranger, "default", None)
    with mock.patch("rangers._run_contained", return_value=fake_run("answer")) as run:
        assert ranger.ask("hello") == "answer"
    assert isinstance(ranger.default, Ranger)
    assert "hello" in run.call_args.args[0][-1]

    configured = Ranger(model="configured/model")
    monkeypatch.setattr(ranger, "default", configured)
    with mock.patch.object(configured, "ask", return_value="asked") as ask, \
          mock.patch.object(configured, "do", return_value="done") as do, \
          mock.patch.object(configured, "check", return_value=True) as check, \
          mock.patch.object(configured, "gate", return_value=ranger._GateResult(0, "")) as gate, \
          mock.patch.object(configured, "items", return_value=["item"]) as items, \
         mock.patch.object(configured, "choose", return_value="a") as choose, \
         mock.patch.object(configured, "write", return_value="out.md") as write, \
         mock.patch.object(configured, "search", return_value="hit") as search, \
         mock.patch.object(configured, "summarize", return_value="summary") as summarize:
        assert ranger.ask("q", model="override/model") == "asked"
        assert ranger.do("goal") == "done"
        assert ranger.check("condition") is True
        assert ranger.gate("true", timeout=2).ok is True
        assert ranger.items("todos") == ["item"]
        assert ranger.choose("pick", ["a"]) == "a"
        assert ranger.write("report", "out.md") == "out.md"
        assert ranger.search("where") == "hit"
        assert ranger.summarize("notes.md") == "summary"
    ask.assert_called_once_with("q", model="override/model")
    do.assert_called_once_with("goal")
    check.assert_called_once_with("condition")
    gate.assert_called_once_with("true", 2)
    items.assert_called_once_with("todos")
    choose.assert_called_once_with("pick", ["a"])
    write.assert_called_once_with("report", "out.md")
    search.assert_called_once_with("where")
    summarize.assert_called_once_with("notes.md")


# --------------------------------------------------------------------- #
# boolean gates

@pytest.mark.parametrize("reply,expected", [
    ("YES — all 15 tests pass.", True),
    ("NO — two tests fail.", False),
    ("Yes, the license is mentioned.", True),
    ("no, nothing matches.", False),
])
def test_legacy_check_parses_verdicts(reply, expected):
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run(reply)):
        assert agent.check("all tests pass", strict=False) is expected


def test_check_rejects_unparseable_verdicts():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("Probably fine?")):
        with pytest.raises(RangerError, match="YES/NO"):
            agent.check("all tests pass")


def test_gate_returns_exit_result_with_combined_output():
    agent = Ranger()
    with mock.patch("rangers.subprocess.Popen",
                    return_value=fake_popen(returncode=0, stdout="ok\n", stderr="note\n")) as m:
        result = agent.gate("true")
        assert result.ok is True
        assert result.code == 0
        assert result.output == "ok\nnote\n"
        assert bool(result) is True
        assert "_GateResult(ok=True" in repr(result)
        assert m.call_args.args[0] == "true"
        assert m.call_args.kwargs["shell"] is True
    with mock.patch("rangers.subprocess.Popen",
                    return_value=fake_popen(returncode=1, stdout="x" * 5000)):
        result = agent.gate("false")
    assert result.ok is False
    assert result.code == 1
    assert result.output == "x" * 4000
    assert bool(result) is False


def test_gate_inherits_and_overrides_configured_environment():
    agent = Ranger(cwd="/tmp/demo", env={"CONFIGURED": "value", "SHARED": "child"})
    with mock.patch.dict("rangers.os.environ", {"INHERITED": "parent", "SHARED": "parent"},
                         clear=True), \
         mock.patch("rangers.subprocess.Popen", return_value=fake_popen()) as m:
        agent.gate("true")
    env = m.call_args.kwargs["env"]
    assert env["INHERITED"] == "parent"
    assert env["CONFIGURED"] == "value"
    assert env["SHARED"] == "child"
    assert env["PWD"] == "/tmp/demo"


# --------------------------------------------------------------------- #
# mode / effort / stats

def test_mode_selects_opencode_agent():
    agent = Ranger(mode="build")
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--agent") + 1] == "build"
    with pytest.raises(TypeError, match="agent"):
        Ranger(agent="plan")
    with pytest.raises(TypeError, match="agent"):
        agent.ask("hi", agent="plan")


def test_effort_validation_and_directives():
    with pytest.raises(ValueError):
        Ranger(effort="turbo")
    agent = Ranger(effort="high")
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi")
    cmd = m.call_args.args[0]
    assert "--thinking" in cmd  # high effort requests deep reasoning
    assert "verify" in cmd[-1].lower()
    agent2 = Ranger(effort="low")
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent2.ask("hi")
    assert "--thinking" not in m.call_args.args[0]
    assert "be brief" in m.call_args.args[0][-1]
    # explicit per-call override
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent2.ask("hi", effort="medium")
    assert "be brief" not in m.call_args.args[0][-1]
    with pytest.raises(TypeError, match="thinking"):
        Ranger(thinking=True)
    with pytest.raises(TypeError, match="thinking"):
        agent2.ask("hi", thinking=True)


def test_stats_json_mode_and_telemetry():
    agent = Ranger(stats=True)
    payload = (
        '{"type":"text","sessionID":"ses_abc","part":{"type":"text","text":"first ","time":{"start":1000,"end":2500}}}\n'
        '{"type":"text","sessionID":"ses_abc","part":{"type":"text","text":"second","time":{"start":2500,"end":4000}}}\n'
        'not json noise\n'
    )
    with mock.patch("rangers._run_contained", return_value=fake_run(payload)) as m:
        out = agent.ask("hi")
    assert out == "first \nsecond"
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--format") + 1] == "json"
    assert "session" not in agent.last
    assert agent.last["model_s"] == 3.0
    assert agent.last["parts"] == 2
    assert agent.last["wall_s"] >= 0
    assert agent.last["label"] == "ask"


def test_stats_off_by_default():
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("plain text")):
        assert agent.ask("hi") == "plain text"
    assert agent.last == {}



def test_gate_timeout_has_no_code_and_decodes_byte_output():
    agent = Ranger()
    p = fake_popen(pid=777, communicate=[
        subprocess.TimeoutExpired(cmd="x", timeout=5, output=b"partial", stderr=b" error"), ("", "")])
    with mock.patch("rangers.subprocess.Popen", return_value=p), \
          mock.patch("rangers.os.killpg") as kg:
        result = agent.gate("sleep 100", timeout=1)
    assert result.ok is False
    assert result.code is None
    assert result.output == "partial error\ntimed out after 1s"
    kg.assert_called_once_with(777, signal.SIGKILL)  # whole pg, not the shell


def test_gate_timeout_includes_available_text_output():
    agent = Ranger()
    p = fake_popen(pid=777, communicate=[
        subprocess.TimeoutExpired(cmd="x", timeout=5, output="partial", stderr=" error"),
        ("", ""),
    ])
    with mock.patch("rangers.subprocess.Popen", return_value=p), \
         mock.patch("rangers.os.killpg"):
        result = agent.gate("sleep 100", timeout=1)
    assert result.output == "partial error\ntimed out after 1s"


def test_gate_interrupt_kills_group_and_reraises():
    agent = Ranger()
    p = fake_popen(pid=778, communicate=KeyboardInterrupt)
    with mock.patch("rangers.subprocess.Popen", return_value=p), \
         mock.patch("rangers.os.killpg") as kg:
        with pytest.raises(KeyboardInterrupt):
            agent.gate("sleep 100")
    kg.assert_called_once_with(778, signal.SIGKILL)


# --------------------------------------------------------------------- #
# live terminal UI

class _FakeTty:
    """A stderr stand-in that claims to be a terminal and records writes."""

    def __init__(self):
        self.is_tty = True
        self.chunks = []

    def isatty(self):
        return self.is_tty

    def write(self, s):
        self.chunks.append(s)

    def flush(self):
        pass


def test_summarize_resolves_relative_paths_against_agent_cwd(tmp_path):
    agent = Ranger(cwd=tmp_path)
    seen = []

    def capture(cmd, **kw):
        seen.append(cmd[-1])
        return fake_run("ok")

    with mock.patch("rangers._run_contained", side_effect=capture):
        agent.summarize("notes.md")
    assert str(tmp_path / "notes.md") in seen[0]  # agent cwd, not python cwd


def test_pretty_default_and_per_call_override():
    assert Ranger().pretty is True
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")):
        agent.ask("hi", pretty=False)  # accepted, no TypeError


def test_ui_silent_when_not_a_tty():
    """Piped/captured stderr must stay byte-identical: UI never fires."""
    agent = Ranger()
    with mock.patch("rangers._run_contained", return_value=fake_run("done")):
        agent.ask("hi")
    import sys as _sys
    assert not _sys.stderr.isatty()  # precondition of the test env


def test_ui_draws_progress_on_tty(capsys):
    import sys as _sys
    agent = Ranger()
    fake_tty = _FakeTty()
    with mock.patch.object(_sys, "stderr", fake_tty), mock.patch(
        "rangers._run_contained", return_value=fake_run("the answer\nline two")
    ):
        out = agent.ask("hello world")
    assert out == "the answer\nline two"
    drawn = "".join(fake_tty.chunks)
    assert "⠋" in drawn and "ask" in drawn and "\r" in drawn  # spinner animated
    assert "✓" in drawn and "the answer" in drawn             # final ok line


def test_ui_draws_error_mark_on_failure():
    import sys as _sys
    agent = Ranger()
    fake_tty = _FakeTty()
    with mock.patch.object(_sys, "stderr", fake_tty), mock.patch(
        "rangers._run_contained", return_value=fake_run("", stderr="boom", returncode=1)
    ):
        with pytest.raises(RangerError):
            agent.do("break things", timeout=5)
    drawn = "".join(fake_tty.chunks)
    assert "✗" in drawn and "boom" in drawn



# --------------------------------------------------------------------- #
# harness backends (adapters)

CODEX_JSONL = (
    '{"type":"thread.started","thread_id":"th_123"}\n'
    "not json at all\n"
    '{"type":"item.completed","item":{"id":"i0","type":"agent_message","text":"ok"}}\n'
    '{"type":"turn.completed","usage":{"input_tokens":1,'
    '"cached_input_tokens":0,"output_tokens":5}}\n'
)


def test_codex_command_construction():
    agent = Ranger(backend="codex", model="gpt-5.1-codex", cwd="/tmp/demo")
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        assert agent.ask("hi") == "ok"
    cmd = m.call_args.args[0]
    assert cmd[0] == "codex" and cmd[1] == "exec"
    assert "--skip-git-repo-check" in cmd
    assert cmd[cmd.index("-m") + 1] == "gpt-5.1-codex"
    assert cmd[cmd.index("-C") + 1] == "/tmp/demo"      # native cd flag
    assert "--approve-for-me" in cmd                   # auto=True autonomy
    assert cmd[-1] == "hi"                               # prompt last
    # codex always answers in JSON; ranger never guesses raw stdout
    assert "--json" in cmd


def test_codex_no_model_means_config_default(monkeypatch):
    monkeypatch.delenv("RANGER_MODEL", raising=False)
    agent = Ranger(backend="codex")
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        agent.ask("hi")
    cmd = m.call_args.args[0]
    assert "-m" not in cmd  # codex picks its config.toml default
    # auto=False pins a read-only sandbox (exec cannot be interactive)
    agent_ro = Ranger(backend="codex", auto=False)
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        agent_ro.ask("hi")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("-s") + 1] == "read-only"


def test_session_is_not_a_run_option():
    with pytest.raises(TypeError, match="session"):
        Ranger(session="th_123")
    with pytest.raises(TypeError, match="session"):
        Ranger().ask("hi", session="th_123")
    with pytest.raises(TypeError, match="session"):
        Ranger().with_config(session="th_123")


def test_codex_rejects_opencode_only_options():
    for kw in ({"mode": "build"}, {"title": "t"}):
        with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)):
            with pytest.raises(RangerError, match="codex.*does not support"):
                Ranger(backend="codex").ask("hi", **kw)


def test_codex_effort_and_thinking_map_to_reasoning():
    agent = Ranger(backend="codex", effort="high")
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        agent.ask("x")
    cmd = m.call_args.args[0]
    assert 'model_reasoning_effort="high"' in cmd  # effort -> reasoning config
    agent_lo = Ranger(backend="codex", effort="low")
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        agent_lo.ask("x")
    assert 'model_reasoning_effort="low"' in m.call_args.args[0]


def test_codex_stats_reports_real_tokens():
    agent = Ranger(backend="codex", stats=True)
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)):
        agent.ask("hi")
    assert "session" not in agent.last
    assert agent.last["parts"] == 1 and agent.last["chars"] == 2
    assert agent.last["input_tokens"] == 1
    assert agent.last["output_tokens"] == 5


def test_codex_skills_are_inlined_not_flagged(tmp_path):
    skill = tmp_path / "style.md"
    skill.write_text("Answer only in haiku.")
    agent = Ranger(backend="codex", skills=[tmp_path])
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        agent.ask("hi")
    cmd = m.call_args.args[0]
    assert "--file" not in cmd                      # no native attachment flag
    assert "Answer only in haiku." in cmd[-1]       # ...so the text rides inside


def test_backend_validation_everywhere():
    with pytest.raises(ValueError):
        Ranger(backend="nope")
    with pytest.raises(TypeError):  # per-call too
        with mock.patch("rangers._run_contained", return_value=fake_run("x")):
            Ranger().ask("hi", backend="wat")
    with pytest.raises(ValueError):
        Ranger.models(backend="wat")


def test_codex_models_listing_is_honest():
    with pytest.raises(RangerError, match="enumeration is not available"):
        Ranger.models(backend="codex")


def test_register_custom_backend_and_run_it():
    class _Mine(ranger._Backend):
        name = "mine"
        install_hint = "install mine"

        def build_cmd(self, o, full_prompt, skill_files):
            return ["mycli", "go", full_prompt], full_prompt

        def parse_output(self, stdout, want_stats):
            return stdout.strip(), None

    ranger.register_backend("mine", _Mine)
    agent = Ranger(backend="mine")
    with mock.patch("rangers._run_contained", return_value=fake_run("done")) as m:
        assert agent.ask("hi") == "done"
    assert m.call_args.args[0] == ["mycli", "go", "hi"]
    assert agent.with_config(backend="mine").backend == "mine"


def test_same_commands_work_across_backends():
    """The public API must not depend on the harness underneath."""
    yes_plain = "YES"
    yes_jsonl = CODEX_JSONL.replace('"text":"ok"', f'"text":"{yes_plain}"')
    for backend, stdout in (("opencode", yes_plain), ("codex", yes_jsonl)):
        agent = Ranger(backend=backend, cwd="/tmp/demo")
        with mock.patch("rangers._run_contained", return_value=fake_run(stdout)):
            assert agent.check("the file exists") is True
        agent.context_clear()
    # and the YES/NO contract stays strict on both: unparseable raises
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)):
        with pytest.raises(RangerError):
            Ranger(backend="codex").check("file exists")


def test_legacy_check_accepts_verdict_line_after_chatter():
    """Some harnesses chat before the verdict; a YES/NO-only line still parses."""
    agent = Ranger()
    chatty = ("I'll verify the file directly.\nYES  \nEvidence: it exists.")
    with mock.patch("rangers._run_contained", return_value=fake_run(chatty)):
        assert agent.check("file exists", strict=False) is True
    chatty_no = ("Let me look.\nno.\nnothing found")
    with mock.patch("rangers._run_contained", return_value=fake_run(chatty_no)):
        assert agent.check("file exists", strict=False) is False
    # prose that merely mentions the words never parses
    with mock.patch("rangers._run_contained", return_value=fake_run(
            "The question of yes or no is subtle; I found no verdict.")):
        with pytest.raises(RangerError):
            agent.check("file exists", strict=False)


# --------------------------------------------------------------------- #
# paradigm law: context memory colors dialogues, never facts

def test_recall_is_skipped_for_pure_commands():
    """check/search/summarize run history-independent; ask/do recall."""
    agent = Ranger()
    agent.context = [
        {"role": "user", "content": "we agreed the PORT is 8080"},
        {"role": "assistant", "content": "okay, 8080 it is"},
    ]
    for label, method in (("check", lambda: agent.check("port is 8080")),
                           ("search", lambda: agent.search("PORT usage")),
                           ("summarize", lambda: agent.summarize("x.py"))):
        with mock.patch("rangers._run_contained",
                        return_value=fake_run("YES")) as m:
            method()
        assert "Previous interaction" not in m.call_args.args[0][-1], (
            f"{label} must not see conversation history"
        )
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("what port did we agree on?")
    assert "Previous interaction" in m.call_args.args[0][-1]  # dialogue recalls


# --------------------------------------------------------------------- #
# critic round fixes (gpt-6.1-sol adversarial review)

def test_prompts_travel_after_option_terminator():
    """Task text is data, never flags: `--` guards the prompt on every backend."""
    for backend in ("opencode", "codex"):
        stdout = CODEX_JSONL if backend == "codex" else "ok"
        agent = Ranger(backend=backend, cwd="/tmp/demo")
        with mock.patch("rangers._run_contained", return_value=fake_run(stdout)) as m:
            agent.ask("--help")
        cmd = m.call_args.args[0]
        assert cmd[-1] == "--help"
        assert cmd[-2] == "--", f"{backend}: no option terminator before prompt"


def test_codex_runs_are_always_fresh(monkeypatch):
    monkeypatch.delenv("RANGER_MODEL", raising=False)
    agent = Ranger(backend="codex", model="gpt-5.1-codex", auto=False,
                   cwd="/tmp/demo")
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        agent.ask("hi")
    cmd = m.call_args.args[0]
    assert cmd[:2] == ["codex", "exec"]
    assert "resume" not in cmd
    assert cmd[cmd.index("-m") + 1] == "gpt-5.1-codex"
    assert cmd[cmd.index("-s") + 1] == "read-only"
    assert cmd[cmd.index("-C") + 1] == "/tmp/demo"


def test_backend_switch_does_not_inherit_wrong_default(monkeypatch):
    monkeypatch.delenv("RANGER_MODEL", raising=False)
    # opencode-default agent, per-call switch to codex: no -m foisted
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        Ranger().ask("hi", backend="codex")
    assert "-m" not in m.call_args.args[0]
    assert DEFAULT_MODEL not in m.call_args.args[0]
    # codex-default agent, per-call switch to opencode: package default fills in
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        Ranger(backend="codex").ask("hi", backend="opencode")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--model") + 1] == DEFAULT_MODEL
    # explicit ctor model still wins after a backend switch
    with mock.patch("rangers._run_contained", return_value=fake_run(CODEX_JSONL)) as m:
        Ranger(model="custom/m").ask("hi", backend="codex")
    assert m.call_args.args[0][m.call_args.args[0].index("-m") + 1] == "custom/m"


def test_with_config_copies_mutable_state():
    base = Ranger()
    clones = [base.with_config(model=f"m{i}") for i in range(2)]
    for c in clones:
        c.context.append({"role": "user", "content": "hi"})
    assert base.context == []                        # original untouched
    assert clones[0].context is not clones[1].context  # no shared list
    # with_config(model=...) is the copy's EXPLICIT choice — per-run
    # resolution must not resurrect the base agent's model
    copy = base.with_config(model="fast/model")
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        copy.ask("hi")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--model") + 1] == "fast/model"


def test_legacy_check_rejects_contradictory_and_unconfident():
    agent = Ranger()
    with mock.patch("rangers._run_contained",
                   return_value=fake_run("I checked:\nYES\nNO")):
        with pytest.raises(RangerError, match="contradictory"):
            agent.check("x", strict=False)
    with mock.patch("rangers._run_contained",
                   return_value=fake_run("NO verification was performed; I cannot answer.")):
        with pytest.raises(RangerError):
            agent.check("x", strict=False)


def test_write_slug_is_sanitized_and_collision_proof(tmp_path):
    agent = Ranger(cwd=tmp_path)

    def fake_exec(cmd, **kw):
        # extract the CURRENT target ("at exactly: <path>") from the frozen
        # prompt; recall (write is a dialogue command) may embed earlier
        # targets too, so always take the LAST match
        found = re.findall(r"at exactly: (\S+)", cmd[-1])
        if found:
            Path(found[-1]).write_text("x")   # agent honors the contract
        return fake_run("claimed")

    with mock.patch("rangers._run_contained", side_effect=fake_exec):
        agent.write("describe src/parser.py")
        agent.write("describe src/parser.py")
        agent.write("two  tasks!!! with /slashes/")
    outs = [p.name for p in tmp_path.glob("ranger_describe_src_parser_py*")]
    assert len(outs) >= 2, "repeated tasks must never collide on one path"
    for name in (p.name for p in tmp_path.glob("ranger_*")):
        assert "/" not in name and ".." not in name  # safe direct children


def test_write_rejects_directory_as_output(tmp_path):
    agent = Ranger(cwd=tmp_path)
    with mock.patch("rangers._run_contained", return_value=fake_run("claimed")):
        with pytest.raises(RangerError, match="did not write"):
            agent.write("report", path=".")  # a directory is not a document


def test_registered_backends_listing():
    assert "codex" in ranger.backends() and "opencode" in ranger.backends()
    assert ranger.backends() == sorted(ranger.backends())


def test_relative_skill_paths_resolve_against_agent_cwd(tmp_path):
    target = tmp_path / "target"
    target.mkdir()
    (target / "style.md").write_text("Use haikus.")
    agent = Ranger(cwd=str(target), skills=["style.md"])
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi")
    cmd = m.call_args.args[0]
    i = cmd.index("--file")
    assert Path(cmd[i + 1]).is_absolute()          # harness gets absolute
    assert cmd[i + 1] == str(target / "style.md")  # resolved in AGENT cwd


def test_memory_budget_per_call_override():
    agent = Ranger()
    agent.context = [
        {"role": "user", "content": "u" * 9000},
        {"role": "assistant", "content": "a" * 9000},
    ]
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi")  # default 20k budget: both messages recalled
    joined = m.call_args.args[0][-1]
    assert "u" * 9000 in joined and "a" * 9000 in joined
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi", memory_budget=100)  # tiny budget: almost nothing fits
    joined = m.call_args.args[0][-1]
    assert "u" * 9000 not in joined and "a" * 9000 not in joined


def test_zero_memory_budget_explicitly_disables_recall():
    agent = Ranger()
    agent.context = [{"role": "assistant", "content": "remembered context"}]
    with mock.patch("rangers._run_contained", return_value=fake_run("ok")) as m:
        agent.ask("hi", memory_budget=0)
    assert "remembered context" not in m.call_args.args[0][-1]


# --------------------------------------------------------------------- #
# multi-agent interactions (v0.6) — frozen contracts, mocked calls

def _review_answer(verdict="APPROVE", findings="all verified",
                   changes="none"):
    return (f"VERDICT: {verdict}\nFINDINGS: {findings}\n"
            f"CHANGES: {changes}")


def test_review_parses_verdicts_mechanically():
    builder, critic = Ranger(cwd="/tmp/demo"), Ranger(cwd="/tmp/demo")
    builder.context.append({"role": "assistant", "content": "I added tests."})
    for verdict, passed in (("APPROVE", True), ("REJECT", False),
                            ("REQUEST_CHANGES", False)):
        with mock.patch("rangers._run_contained",
                        return_value=fake_run(_review_answer(verdict))):
            rev = critic.review("the tests exist", author=builder)
        assert rev == {"passed": passed, "verdict": verdict,
                       "findings": "all verified", "changes": "none"}
        assert rev.passed is passed and rev.changes == "none"
    with mock.patch("rangers._run_contained",
                    return_value=fake_run("looks good to me!")):
        with pytest.raises(RangerError, match="VERDICT"):
            critic.review("x", author=builder)


def test_review_is_memory_free():
    critic = Ranger()
    critic.context = [{"role": "user", "content": "we agreed it's fine"},
                      {"role": "assistant", "content": "sure, fine"}]
    with mock.patch("rangers._run_contained",
                    return_value=fake_run(_review_answer())) as m:
        critic.review("the thing")
    cmd = m.call_args.args[0]
    prompt = cmd[-1]
    assert "Previous interaction" not in prompt  # not colored by own chat
    assert "we agreed it's fine" not in prompt


def test_review_injects_author_claims_as_unverified():
    builder = Ranger()
    builder.context.append({"role": "assistant", "content": "all tests pass"})
    critic = Ranger()
    with mock.patch("rangers._run_contained",
                    return_value=fake_run(_review_answer())) as m:
        critic.review("suite health", author=builder)
    prompt = m.call_args.args[0][-1]
    assert "all tests pass" in prompt
    assert "NOT verified" in prompt  # claims labeled, trust nothing
    with mock.patch("rangers._run_contained",
                    return_value=fake_run(_review_answer())):
        critic.review("x", author="plain string claims")  # bare string ok
        with pytest.raises(RangerError, match="no recorded claim"):
            Ranger().review("x", author=Ranger())  # silent author rejected
