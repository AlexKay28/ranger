"""Offline behavior of the live graph and its streaming transport."""

import io
import json
import os
import re
import subprocess
import sys
from types import SimpleNamespace

import pytest

from rangers import Agent, Budget, Decider, Goal, Harness, Job, Ranger, ScriptedBackend, Step, Workflow
from rangers._live import Panel, _width, active, activity
from rangers.process import _run_contained


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def tty(monkeypatch):
    stream = Terminal()
    monkeypatch.setattr("rangers._live.sys", SimpleNamespace(stderr=stream))
    monkeypatch.setenv("COLUMNS", "88")
    monkeypatch.setenv("LINES", "30")
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    return stream


def test_workflow_plan_before_first_call_and_final_state(tty):
    def observe(prompt):
        assert "first" in tty.getvalue() and "second" in tty.getvalue()
        assert "Recheck first" in tty.getvalue()
        return "Done"

    worker = Agent("demo", backend=ScriptedBackend([observe]), estimated_call_usd=0.03)
    method = Harness(budget=Budget(max_attempts=1))
    result = Workflow(Job("first", worker, method, Goal("secret", ["false"])),
                      Job("second", worker, method, Goal("skip", ["true"]), ["first"])).run()
    text = tty.getvalue()
    assert not result and "FAILED" in text and "Blocked" in text
    assert "← first" in text and "est. $0.0300" in text and "secret" not in text
    assert "\033[1;96m" in text and active.get() is None


def test_silent_pipes_and_explicit_opt_out(tty, monkeypatch):
    method = Harness(Step("step", "fixture", "false", 1))
    method.run(Ranger(backend=ScriptedBackend(["test"])), pretty=False)
    assert not tty.getvalue()
    stream = io.StringIO()
    monkeypatch.setattr("rangers._live.sys", SimpleNamespace(stderr=stream))
    method.run(Agent("fixture", backend=ScriptedBackend(["test"])), pretty=True)
    assert not stream.getvalue()


def test_no_color_and_error_cleanup(tty, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    worker = Decider("fixture", backend=ScriptedBackend(["retry", "stop"]))
    assert worker.decide("pick", ["stop", "retry"]).choice == "retry"
    assert "retry" in tty.getvalue() and not re.search(r"\033\[[0-9;]*m", tty.getvalue())
    with pytest.raises(KeyboardInterrupt):
        def cancel(prompt):
            raise KeyboardInterrupt
        Harness(Step("check", "test", "false")).run(Agent("f", backend=ScriptedBackend([cancel])))
    assert "KeyboardInterrupt" in tty.getvalue() and active.get() is None
    worker.decide("pick", ["stop", "retry"])
    assert "stop" in tty.getvalue()


def test_viewport_and_untrusted_text(tty, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    panel = Panel("Harness", tty)
    panel.add("invoice", "模型" * 25, {"steps": [{"name": str(i)} for i in range(50)]})
    panel.begin(dict(step="41", kind="gate", command="pytest -q"))
    panel.event = ("Update", "wide\033[2J\n" + "界" * 80)
    lines = panel.lines(42, 8)
    assert len(lines) == 8 and any("41" in line for line in lines)
    assert all(_width(line) <= 42 and "\033" not in line and "\n" not in line for line in lines)


def test_activity_filters_private_content():
    def event(kind, **fields):
        return json.dumps({"type": "item.started", "item": {"type": kind, **fields}})

    for line in ("{", "null", event("reasoning", text="private"),
                 '{"type":"reasoning","part":{"type":"reasoning","text":"private"}}'):
        assert activity(line, True) is None
    tool = activity(event("command_execution", command="pytest --token secret"), True)
    assert tool == ("Tool", "pytest · running")
    assert activity('{"part":{"type":"tool","tool":"read","state":{"status":"completed"}}}', False) == (
        "Tool", "read · completed")
    message = event("agent_message", phase="commentary", text="Reviewing parser")
    assert "Reviewing parser" not in str(activity(message, False))
    assert activity(message, True) == ("Update", "Reviewing parser")


@pytest.mark.skipif(os.name != "posix", reason="POSIX CLI observer")
def test_live_codex_tool_before_completion(tty, tmp_path, monkeypatch):
    fake = tmp_path / "codex"
    fake.write_text(f"""#!{sys.executable}
import json, sys, time
sys.stderr.write('x' * 100000)
print(json.dumps(dict(type='item.started',item=dict(type='mcp_tool_call',tool='lookup',arguments='secret'))),flush=True)
time.sleep(.35)
print(json.dumps(dict(type='item.completed',item=dict(type='agent_message',text='yes'))))
print(json.dumps(dict(type='turn.completed',usage=dict(input_tokens=42,output_tokens=3))))
""")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    result = Decider("fixture", backend="codex", timeout=5).decide("question", ["yes", "no"])
    assert result.choice == "yes" and result.metrics.input_tokens == 42
    text = tty.getvalue()
    assert "lookup · running" in text and "secret" not in text
    assert "45 tokens" in text and "cost unknown" in text


@pytest.mark.skipif(os.name != "posix", reason="POSIX CLI observer")
def test_streaming_timeout_and_partial_lines():
    seen = []
    cmd = [sys.executable, "-c", "import time; print('started',flush=True); time.sleep(10)"]
    with pytest.raises(subprocess.TimeoutExpired):
        _run_contained(cmd, timeout=.5, start_new_session=True,
                       capture_output=True, text=True, on_line=seen.append)
    assert seen == ["started"]
    cmd = [sys.executable, "-c", "import os; os.write(1,b'a'*70000+b'\\nsecond\\nthird')"]
    result = _run_contained(cmd, start_new_session=True, timeout=3,
                            capture_output=True, text=True, on_line=seen.append)
    assert result.stdout == "a"*70000 + "\nsecond\nthird"
    assert seen[-1] == "second"
