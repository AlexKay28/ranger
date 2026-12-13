"""Onboarding should work without credentials or a configured model."""

import inspect
import json
import subprocess
import sys
from pathlib import Path

import rangers


def cli(*args, check=True):
    return subprocess.run([sys.executable, "-m", "rangers", *args], check=check,
                          text=True, capture_output=True, timeout=15)


def test_api_reflects_installed_signatures():
    data = json.loads(cli("api", "--json").stdout)
    assert data["version"] == rangers.__version__
    for name in ("Agent", "Harness", "Goal", "evaluate", "optimize"):
        assert data["signatures"][name] == str(inspect.signature(getattr(rangers, name)))
    assert data["signatures"]["Harness.run"] == str(inspect.signature(rangers.Harness.run))
    assert inspect.getdoc(rangers.Harness.run) in cli("api", "Harness.run").stdout
    assert cli("api", "no_such_api", check=False).returncode != 0


def test_skill_install_is_explicit_and_preserves_edits(tmp_path):
    target = tmp_path / "rangers" / "SKILL.md"
    content = cli("skill").stdout
    assert content == Path(rangers.__file__).with_name("SKILL.md").read_text(encoding="utf-8")
    assert not target.exists()
    for _ in range(2):
        cli("skill", "--install", str(tmp_path))
        assert target.read_text(encoding="utf-8") == content
    target.write_text("custom", encoding="utf-8")
    assert cli("skill", "--install", str(tmp_path), check=False).returncode != 0
    assert target.read_text(encoding="utf-8") == "custom"


def test_printed_demo_runs_and_rechecks_after_wrong_answer():
    source = cli("demo", "--source").stdout
    replay = subprocess.run([sys.executable, "-c", source], text=True, capture_output=True,
                            timeout=15, check=True)
    assert replay.stdout == cli("demo").stdout
    assert "attempt 1 exit 1" in replay.stdout
    assert "achieved=True attempts=2 cost_source=offline" in replay.stdout


def test_skill_recipe_accepts_green_without_model(tmp_path):
    text = cli("skill").stdout
    source = text.split("```python\n", 1)[1].split("```", 1)[0]
    namespace = {}
    exec(source, namespace)
    result = namespace["repair"](tmp_path, "unused", "true")
    assert result.achieved and result.attempts == 0


def test_doctor_checks_requested_backend_without_launching_it(monkeypatch):
    monkeypatch.setenv("PATH", "")
    report = cli("doctor", "--backend", "codex", "--json", check=False)
    assert report.returncode == 1
    assert json.loads(report.stdout)["missing_required"] == ["grep", "codex"]


def test_starter_offline_and_no_overwrite(tmp_path, monkeypatch):
    project = tmp_path / "new project"
    cli("init", project)
    monkeypatch.setenv("PYTHONPATH", str(Path(rangers.__file__).resolve().parents[1]))
    for args in (["main.py"], ["-m", "unittest", "-v"]):
        subprocess.run([sys.executable, *args], cwd=project, check=True, timeout=15)
    target = project / "main.py"
    target.write_text("custom")
    assert cli("init", project, check=False).returncode == 2
    assert target.read_text() == "custom"


def test_recipes_are_standalone():
    recipes = json.loads(cli("examples", "--json").stdout)
    assert {"demo", "harness_transfer", "regression_guard"} <= recipes.keys()
    for name in recipes:
        source = cli("examples", name).stdout
        subprocess.run([sys.executable, "-c", source], check=True, timeout=15)


def test_explain_replays_without_running_stored_commands(tmp_path):
    trace = tmp_path / "run.json"
    cli("demo", "--trace", trace)
    assert cli("demo", "--trace", trace, check=False).returncode == 2
    report = json.loads(cli("explain", trace, "--json").stdout)
    assert report["achieved"] and report["cost_source"] == "offline"
    marker = tmp_path / "marker"
    command = f"touch '{marker}' && false"
    harness = rangers.Harness(rangers.Step("test", "secret", command, 0))
    result = harness.run(rangers.Ranger(cwd=tmp_path, backend=rangers.ScriptedBackend([])))
    marker.unlink()
    trace.write_text(json.dumps(harness.trace(result)))
    report = cli("explain", trace, "--json").stdout
    assert not json.loads(report)["achieved"] and "secret" not in report
    assert not marker.exists()
    data = json.loads(trace.read_text())
    data["events"] = []
    trace.write_text(json.dumps(data))
    assert cli("explain", trace, check=False).returncode == 2


def test_explain_latest_metrics(tmp_path):
    from rangers.demo import run_repair

    log = tmp_path / "metrics.jsonl"
    log.write_text("".join(json.dumps(run_repair(n).metrics) + "\n" for n in (2, 1)))
    report = json.loads(cli("explain", log, "--json").stdout)
    assert report["goal_calls"] == 1 and not report["achieved"]
    assert report["exit_code"] == 1


def test_learn_grades_predictions():
    answers = dict(accepted=False, attempts=2, gates=4)
    assert json.loads(cli("learn", "--json").stdout).keys() == answers.keys()
    assert json.loads(cli("learn", "--json", "--answers", json.dumps(answers)).stdout)["passed"]
    answers["gates"] = 2
    result = cli("learn", "--json", "--answers", json.dumps(answers), check=False)
    assert result.returncode == 1 and "gates" in json.loads(result.stdout)["hints"]


def test_preflight_compares_workers_without_running_gates(tmp_path):
    marker = tmp_path / "ran"
    goal = rangers.Goal("private task", [f"touch '{marker}'"])
    harness = rangers.Harness(budget=rangers.Budget())
    reports = [harness.preflight(rangers.Agent("model", backend=name, system="private system",
                                              effort="low"), goal)
               for name in ("codex", "opencode")]
    codex, opencode = reports
    assert codex["plan_hash"] == opencode["plan_hash"]
    assert codex["system_delivery"] == "prompt"
    assert codex["effort_delivery"] == ["prompt", "cli"]
    assert opencode["effort_delivery"] == ["prompt"]
    assert codex["cost_priority"] == ["unavailable"] and codex["warnings"]
    assert opencode["cost_priority"][0] == "reported_if_available"
    assert "private" not in json.dumps(reports) and not marker.exists()


def test_preflight_matches_runtime_admission_and_preserves_fixture(tmp_path):
    agent = rangers.Agent("fixture", cwd=tmp_path, estimated_call_usd=0.25,
                          backend=rangers.ScriptedBackend(["only response"]))
    goal = rangers.Goal("task", ["false"])
    for limit in (0.24, 0.25):
        harness = rangers.Harness(budget=rangers.Budget(max_attempts=1, max_cost=limit,
                                                      max_call_cost=0.1))
        report = harness.preflight(agent, goal)
        assert report["reservation_usd"] == 0.25
        result = harness.run(agent, goal)
        assert result.metrics.plan_hash == report["plan_hash"]
        assert report["first_call_blocked_by"] == (["max_cost"] if limit < 0.25 else [])
        assert result.attempts == (0 if report["first_call_blocked_by"] else 1)


def test_nested_skill_install_topics_and_starter(tmp_path):
    import re

    cli("skill", "--install", tmp_path)
    root = tmp_path / "rangers"
    starter = tmp_path / "starter"
    cli("init", starter)
    links = re.findall(r"\]\((references/[a-z]+\.md)\)", (root / "SKILL.md").read_text())
    assert set(links) == {f"references/{name}.md" for name in
                          ("harness", "decisions", "workflows", "evaluation")}
    for link in links:
        text = (root / link).read_text(encoding="utf-8")
        assert text == cli("skill", "--topic", Path(link).stem).stdout
        assert text == (starter / link).read_text(encoding="utf-8")
        for code in re.findall(r"```python\n(.*?)```", text, re.S):
            exec(code, {})
    assert cli("skill", "--topic", "../demo", check=False).returncode == 2
    edited = root / links[-1]
    edited.write_text("custom")
    (root / "SKILL.md").unlink()
    assert cli("skill", "--install", tmp_path, check=False).returncode == 2
    assert edited.read_text() == "custom"
    assert not (root / "SKILL.md").exists()
