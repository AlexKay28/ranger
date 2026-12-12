"""Portable definitions and deterministic dependency execution."""

import json
from dataclasses import replace

import pytest

from rangers import (Agent, AgentBundle, Budget, Goal, Harness, Job, Pricing,
                     ScriptedBackend, Workflow, discover_backends)
from rangers.adapters import _BACKEND_CLASSES


def test_bundle_round_trip_and_local_override(tmp_path):
    agent = Agent("author", system="Plan", pricing=Pricing(2, 4), auto=False)
    skills = {"Currency": "Use €", "Checks": "Review totals"}
    bundle = AgentBundle(agent, skills)
    skills.clear()
    path = tmp_path / "agent.json"
    bundle.save(path)
    restored = AgentBundle.load(path)
    assert restored == bundle
    worker = restored.bind(cwd=tmp_path, model="worker")
    assert worker.system == "Plan\n\n## Currency\nUse €\n\n## Checks\nReview totals"
    assert worker.pricing == agent.pricing and worker.cwd == tmp_path
    assert worker.model == "worker" and not worker.auto
    assert "cwd" not in json.loads(path.read_text())["agent"]
    with pytest.raises(FileExistsError):
        restored.save(path)
    with pytest.raises(TypeError):
        AgentBundle(Agent("fixture", backend=ScriptedBackend([])))
    with pytest.raises(ValueError):
        AgentBundle(worker)


def test_load_is_inert_and_schema_checked(tmp_path):
    path = tmp_path / "goal.json"
    marker = tmp_path / "marker"
    goal = Goal("task", [f"touch '{marker}'"])
    goal.save(path)
    assert Goal.load(path) == goal and not marker.exists()
    with pytest.raises(FileExistsError):
        goal.save(path)
    with pytest.raises(ValueError):
        AgentBundle.load(path)
    data = json.loads(path.read_text())
    for change in ({"schema": "rangers.goal.v2"}, {"checks": {"true": 1}}, {"extra": 1}):
        path.write_text(json.dumps({**data, **change}))
        with pytest.raises(ValueError):
            Goal.load(path)


def job(root, name, check, responses=(), needs=()):
    worker = Agent(name, cwd=root, backend=ScriptedBackend(responses), estimated_call_usd=0.1)
    return Job(name, worker, Harness(budget=Budget(max_attempts=1)), Goal(name, [check]), needs)


def test_workflow_rechecks_previous_goals_after_later_edits(tmp_path):
    original = tmp_path / "original"
    original.touch()

    def change(prompt):
        original.unlink()
        (tmp_path / "new").touch()
        return "Done"

    workflow = Workflow(job(tmp_path, "edit", "test -e new", [change], ["original"]),
                        job(tmp_path, "original", "test -e original"))
    assert list(workflow.preflight()) == ["original", "edit"]
    assert original.exists()
    result = workflow.run()
    assert all(result.runs.values()) and not result
    assert not result.checks["original"].achieved and result.checks["edit"].achieved
    assert result.cost_usd == 0.1 and result.attempts == 1


def test_failed_dependencies_block_only_descendants(tmp_path):
    graph = Workflow(job(tmp_path, "a", "false", ["done"]),
                     job(tmp_path, "b", "false", needs=["a"]),
                     job(tmp_path, "c", "false", needs=["b"]),
                     job(tmp_path, "d", "true"))
    report = graph.run(log_path=tmp_path / "metrics.jsonl")
    assert not report and report.blocked == {"b": ["a"], "c": ["b"]}
    assert report.runs["d"].achieved and report.attempts == 1
    assert len((tmp_path / "metrics.jsonl").read_text().splitlines()) == 2


def test_invalid_graph_or_configuration_fails_before_dispatch(tmp_path):
    first = job(tmp_path, "a", "touch started")
    second = job(tmp_path, "b", "true", needs=["a"])
    for jobs in ((), (first, first), (second,), (replace(first, depends_on=["b"]), second)):
        with pytest.raises(ValueError):
            Workflow(*jobs)
    with pytest.raises(ValueError):
        Workflow(first, replace(second, agent=Agent("bad", backend="missing_backend"))).run()
    assert not (tmp_path / "started").exists()


def test_restored_goal_rechecks_current_workspace(tmp_path):
    from rangers.recipes.workflow import session

    AgentBundle(Agent("fixture"), {"Currency": "Use integer cents."}).save(tmp_path / "worker.json")
    Goal("total", ["grep -qx 375 total"]).save(tmp_path / "invoice.json")
    assert session(tmp_path).attempts == 2
    assert session(tmp_path).attempts == 0
    (tmp_path / "receipt").write_text("wrong")
    assert session(tmp_path).attempts == 1


def test_discovery_filters_capabilities_without_invoking_backends(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    fake = tmp_path / "opencode"
    fake.write_text("#!/bin/sh\ntouch started\n")
    fake.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setitem(_BACKEND_CLASSES, "unknown", object)
    report = discover_backends()
    assert report["unknown"]["available"] is None
    assert not report["codex"]["available"] and report["opencode"]["available"]
    assert "codex" not in discover_backends(require_cost=True)
    assert "opencode" not in discover_backends(effort="low")
    assert "opencode" in discover_backends(require_cost=True, effort="high")
    assert not (tmp_path / "started").exists()
