"""Regression cases for previously silent success paths."""

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from rangers import (
    Ranger, RangerError, RangerHarnessError, RangerProtocolError, Result,
    ScriptedBackend,
)


@pytest.mark.parametrize("reply", [
    "YES\nI cannot verify this", "YES or NO?", "No errors were found.", "Yes, but actually no.", "YES\nNO",
    "NO\nYES", "YES\nNO, tests failed", "maybe\nYES", "YES\none\ntwo", "",
])
def test_strict_check_rejects_prose(reply):
    with pytest.raises(RangerProtocolError):
        Ranger(backend=ScriptedBackend([reply])).check("did tests pass?")


def test_scripted_backend_is_local_and_tracks_calls():
    backend = ScriptedBackend(["yes\nEvidence: ok", "NO", lambda prompt: prompt])
    agent = Ranger(backend=backend, memory=False)
    with patch("rangers.subprocess.Popen", side_effect=AssertionError):
        assert agent.check("ready")
        assert not agent.check("done")
        assert agent.ask("echo") == "echo"
        assert len(backend.prompts) == 3
        with pytest.raises(RangerHarnessError, match="remaining"):
            agent.ask("extra")


def test_choose_preserves_punctuation():
    assert Ranger(backend=ScriptedBackend(["OK."])).choose("which", ["OK", "OK."]) == "OK."


def test_results_use_status_when_present():
    assert not Result(achieved=False, events=[1])
    assert not Result(passed=False, verdict="REJECT")
    assert Result(achieved=True) and Result(passed=True)
    assert Result(other=False) and not Result()


def test_empty_summary_preserves_history_and_retention_is_separate():
    agent = Ranger(backend=ScriptedBackend(["a", "b", "   "]), history_limit=1)
    agent.ask("first")
    agent.ask("second")
    before = agent.context.copy()
    assert [m["content"] for m in before] == ["second", "b"]
    with pytest.raises(RangerProtocolError):
        agent.context_compact()
    assert agent.context == before
    with pytest.raises(ValueError):
        agent.with_config(history_limit=-1)


def test_write_stages_and_validates_replacement(tmp_path):
    out = tmp_path / "answer.json"
    out.write_text("original")

    def create(prompt):
        target = Path(prompt.split("at exactly: ")[-1].splitlines()[0])
        assert target != out and not target.exists()
        target.write_text('{"value":42}')
        return str(target)

    agent = Ranger(backend=ScriptedBackend(["done", create, create]), cwd=tmp_path)
    with pytest.raises(RangerError):
        agent.write("generate", out)
    with pytest.raises(RangerError):
        agent.write("generate", out, validate=lambda path: False)
    assert out.read_text() == "original" and list(tmp_path.iterdir()) == [out]
    assert agent.write("generate", out, validate=lambda path: json.loads(path.read_text())["value"] == 42) == str(out)
    assert json.loads(out.read_text()) == {"value": 42}


@pytest.mark.parametrize("backend,payload", [
    ("codex", '{"type":"turn.failed"}'),
    ("codex", '{"type":"item.completed","item":{"type":"agent_message","text":"partial"}}'),
    ("codex", '{"type":"turn.completed"}'),
    ("codex", '{"type":"item.completed","item":true}'),
    ("opencode", '{"type":"error"}'),
    ("opencode", '{"part":{"type":"text","text":3}}'),
    ("opencode", '{"unrecognized":1}'),
    ("opencode", "{bad"),
])
def test_bad_stream_rejected_even_on_successful_exit(backend, payload):
    agent = Ranger(backend=backend, stats=True)
    with patch("rangers._run_contained", return_value=subprocess.CompletedProcess([], 0, payload, "")):
        with pytest.raises(RangerHarnessError):
            agent.ask("test")
    assert agent.context == [] and agent.last == {}


def test_gate_merges_streams_and_caps_large_output():
    agent = Ranger()
    assert agent.gate("printf first >&2; printf last").output == "firstlast"
    result = agent.gate("head -c 1000000 /dev/zero; printf end")
    assert len(result.output) == 4000 and result.output.endswith("end")


@pytest.mark.parametrize("backend", ["codex", "opencode"])
def test_cli_protocol_through_real_subprocess(tmp_path, backend):
    """Exercise PATH, argv, stdin and JSON decoding without provider access."""
    import os
    import sys

    executable = tmp_path / backend
    executable.write_text(
        f"#!{sys.executable}\n" + """
import json
import sys
from pathlib import Path

assert sys.argv[-2] == "--"
assert sys.stdin.read() == ""
prompt = sys.argv[-1]
if Path(sys.argv[0]).name == "codex":
    assert "--json" in sys.argv
    print(json.dumps({"type": "item.completed",
                      "item": {"type": "agent_message", "text": prompt}}))
    print(json.dumps({"type": "turn.failed" if prompt == "fail" else "turn.completed"}))
else:
    assert "--format" in sys.argv
    print(json.dumps({"part": {"type": "text", "text": prompt}}))
    if prompt == "fail":
        print(json.dumps({"type": "error"}))
""", encoding="utf-8")
    executable.chmod(0o700)
    agent = Ranger(backend=backend, memory=False, env={"PATH": str(tmp_path) + os.pathsep + os.defpath},
                   stats=True, pretty=False, cwd=tmp_path)
    assert agent.ask("--test prompt") == "--test prompt"
    assert agent.last["parts"] == 1
    with pytest.raises(RangerHarnessError):
        agent.ask("fail")
    assert agent.last == {}
