"""Offline integration and behavioral tests for the practice harness."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

import rangers

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("mini_env_run", ROOT / "mini-env" / "run.py")
mini = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mini)


def test_evaluate_rejects_wrong_types_and_invalid_json():
    assert mini.evaluate('{"passed": 0, "explanation": "x"}', {"passed": False})
    assert mini.evaluate('```json\n{}\n```', {})
    assert mini.evaluate('{"passed": false}', {"passed": False})
    assert not mini.evaluate('{"passed": false, "explanation": "exit 1"}', {"passed": False})


def test_feedback_is_bounded_and_runs_do_not_overwrite(tmp_path):
    calls = []
    class FakeAgent:
        def __init__(self, **kwargs):
            assert kwargs["auto"] is False and kwargs["retries"] == 0
            self.cwd = kwargs["cwd"]
        def ask(self, prompt):
            calls.append((self.cwd, prompt))
            if len(calls) == 1:
                return '{"source":"check", "passed":true, "explanation":"wrong"}'
            return '{"source":"gate", "passed":false, "explanation":"exit 1"}'
    tasks = mini.load_tasks(["gate"])
    first, results = mini.run(tasks, tmp_path, "model", "fake", 2, 3, FakeAgent)
    assert results[0]["passed"] and len(calls) == 2
    assert "Previous checks failed" in calls[1][1]
    assert calls[0][0] == first / "gate"
    assert json.loads((first / "results.json").read_text())["results"] == results
    assert json.loads((first / "tasks.json").read_text()) == tasks
    second, _ = mini.run(tasks, tmp_path, "model", "fake", 1, 3, FakeAgent)
    assert first != second and (first / "results.json").exists()


def test_failure_and_unknown_task(tmp_path):
    class Broken:
        def __init__(self, **kwargs): pass
        def ask(self, prompt): raise RuntimeError("offline")
    directory, results = mini.run(mini.load_tasks(["budget"]), tmp_path, "m", "fake", 3, 1, Broken)
    assert not results[0]["passed"] and len(results[0]["attempts"]) == 1
    assert "offline" in results[0]["attempts"][0]["error"]
    assert (directory / "results.json").exists()
    with pytest.raises(ValueError, match="unknown tasks"):
        mini.load_tasks(["missing"])


def test_actual_rangers_api_with_local_fake_backend(tmp_path, monkeypatch):
    class LocalBackend(rangers._Backend):
        name = "local_test"
        def build_cmd(self, options, prompt, skill_files):
            answer = json.dumps({"method": "ask", "option": "cwd", "explanation": "Read-only answer in the chosen directory."})
            return [sys.executable, "-c", "print(" + repr(answer) + ")"], prompt
        def parse_output(self, stdout, want_stats):
            return stdout, None
    monkeypatch.setitem(rangers._BACKEND_CLASSES, "local_test", LocalBackend)
    _, results = mini.run(mini.load_tasks(["isolation"]), tmp_path, "fake", "local_test", 1, 10)
    assert results[0]["passed"], results


TRIAGE_PROGRAM = '''import json
from pathlib import Path
import rangers
agent = rangers.Ranger(backend="fixture", cwd=".", memory=False, pretty=False)
tickets = json.loads(Path("tickets.json").read_text())
decisions = [{"id": t["id"], "priority": agent.ask(t["text"]).strip()} for t in tickets]
Path("decisions.json").write_text(json.dumps(decisions))
if not agent.gate("python3 -m json.tool decisions.json"):
    raise SystemExit(1)
'''


def program_response(code):
    return json.dumps({"program": code, "explanation": "triage and verify"})


def test_program_task_executes_real_api_and_rejects_bad_behavior(tmp_path):
    assert mini.evaluate_program(program_response(TRIAGE_PROGRAM), tmp_path, 1) == []
    assert (tmp_path / "attempt-1.py").read_text() == TRIAGE_PROGRAM
    no_asks = TRIAGE_PROGRAM.replace('agent.ask(t["text"]).strip()',
                                     '{"T-1": "urgent", "T-2": "low", "T-3": "normal"}[t["id"]]')
    errors = mini.evaluate_program(program_response(no_asks), tmp_path, 2)
    assert errors == ["expected 3 ask calls"]
    no_gate = TRIAGE_PROGRAM.replace('if not agent.gate("python3 -m json.tool decisions.json"):', 'if False:')
    errors = mini.evaluate_program(program_response(no_gate), tmp_path, 3)
    assert errors == ["missing successful decisions gate"]
    errors = mini.evaluate_program(program_response('raise RuntimeError("candidate broke")'), tmp_path, 4)
    assert "candidate broke" in errors[0] and "exit" in errors[0]
    assert mini.evaluate_program(json.dumps({"explanation": "x"}), tmp_path, 5)
    failed_gate = TRIAGE_PROGRAM.replace("python3 -m json.tool decisions.json", "false decisions.json")
    errors = mini.evaluate_program(program_response(failed_gate), tmp_path, 6)
    assert "gate failed" in errors[0] and "exit 1" in errors[0]


def test_program_task_requires_checks_after_a_successful_exit(tmp_path):
    errors = mini.evaluate_program(program_response("raise SystemExit(0)"), tmp_path, 1)
    assert any("decisions.json" in error for error in errors)
    assert "expected 3 ask calls" in errors
    assert "missing successful decisions gate" in errors

    program = TRIAGE_PROGRAM + "import os\nos._exit(0)\n"
    errors = mini.evaluate_program(program_response(program), tmp_path, 2)
    assert len(errors) == 1 and "could not read completed call evidence" in errors[0]

    program = TRIAGE_PROGRAM + "raise SystemExit(0)\n"
    assert mini.evaluate_program(program_response(program), tmp_path, 3) == []


def test_program_task_checks_decisions_and_minimizes_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("PYTHONOPTIMIZE", "2")
    monkeypatch.setenv("RANGER_MINI_ENV_SENTINEL", "parent-only")
    env_check = '''import os
if "RANGER_MINI_ENV_SENTINEL" in os.environ or "PYTHONOPTIMIZE" in os.environ:
    raise RuntimeError("inherited parent environment")
'''
    program = env_check + TRIAGE_PROGRAM
    assert mini.evaluate_program(program_response(program), tmp_path, 1) == []
    program = program.replace('json.dumps(decisions)', 'json.dumps(decisions[::-1])')
    errors = mini.evaluate_program(program_response(program), tmp_path, 2)
    assert len(errors) == 1 and "decisions mismatch" in errors[0]


def test_program_task_reports_execution_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(mini, "PROGRAM_TIMEOUT", 0.1)
    errors = mini.evaluate_program(program_response("import time\ntime.sleep(60)"), tmp_path, 1)
    assert errors == ["program execution timed out after 0.1 seconds"]


def test_program_task_retry_reports_execution_failure(tmp_path):
    class Fake:
        def __init__(self, **kwargs): pass
        def ask(self, prompt):
            assert "Previous checks failed" not in prompt
            return json.dumps({"program": "raise ValueError('broken')", "explanation": "x"})
    directory, results = mini.run(mini.load_tasks(["triage"]), tmp_path, "m", "fake", 1, 3, Fake)
    assert not results[0]["passed"]
    assert "broken" in results[0]["attempts"][0]["checks"][0]
    assert (directory / "triage" / "attempt-1.py").exists()


def test_post_run_analysis_applies_only_evidence_backed_skill_and_preserves_run(tmp_path):
    class TaskAgent:
        def __init__(self, **kwargs): pass
        def ask(self, prompt):
            return '{"source":"check", "passed":true, "explanation":"wrong"}'
    directory, _ = mini.run(mini.load_tasks(["gate"]), tmp_path, "m", "fake", 1, 3, TaskAgent)
    original_results = (directory / "results.json").read_text()
    original_skill = (directory / "skill.md").read_text()
    target = tmp_path / "SKILL.md"
    target.write_text(original_skill)
    class Analyst:
        def __init__(self, **kwargs):
            assert kwargs["auto"] is False and kwargs["retries"] == 0
        def ask(self, prompt):
            assert '"source":"check"' in json.loads(prompt[prompt.index('{'):])["report"]["results"][0]["attempts"][0]["response"]
            return json.dumps({"analysis": "The gate answer failed the check.", "library_recommendations": "", "evidence": [{"task": "gate", "attempt": 1}], "proposed_skill": "New guidance\n"})
    analysis_dir, record = mini.analyze(directory, "m", "fake", 3, True, Analyst, target)
    assert record["applied"] and not record["improvement_demonstrated"]
    assert target.read_text() == "New guidance\n"
    assert (analysis_dir / "proposed-skill.md").read_text() == target.read_text()
    assert (directory / "results.json").read_text() == original_results
    assert (directory / "skill.md").read_text() == original_skill
    _, second = mini.analyze(directory, "m", "fake", 3, True, Analyst, target)
    assert second["status"] == "skill_changed_since_run" and not second["applied"]


def test_analysis_rejects_unverified_evidence_and_records_errors(tmp_path):
    class Broken:
        def __init__(self, **kwargs): pass
        def ask(self, prompt): raise RuntimeError("offline")
    directory, _ = mini.run(mini.load_tasks(["gate"]), tmp_path, "m", "fake", 1, 3, Broken)
    target = tmp_path / "SKILL.md"
    target.write_text((directory / "skill.md").read_text())
    class Analyst:
        def __init__(self, **kwargs): pass
        def ask(self, prompt):
            return json.dumps({"analysis": "failure", "library_recommendations": "", "evidence": [{"task": "gate", "attempt": 1}], "proposed_skill": "change"})
    analysis_dir, record = mini.analyze(directory, "m", "fake", 3, True, Analyst, target)
    assert record["status"] == "error" and not record["applied"]
    assert "evidence" in record["error"]
    assert json.loads((analysis_dir / "analysis.json").read_text()) == record
    assert target.read_text() == (directory / "skill.md").read_text()
    _, record = mini.analyze(directory, "m", "fake", 3, False, Broken, target)
    assert record["status"] == "error" and "offline" in record["error"]
