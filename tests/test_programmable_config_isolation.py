"""Configuration stays consistent between Ranger instances and calls."""

import subprocess
from unittest import mock

import pytest

from rangers import DEFAULT_MODEL, Ranger


def test_configured_copies_keep_independent_env_and_skills():
    base = Ranger(env={"RANGER_TEST": "base"}, skills=["write brief reports"])
    first = base.with_config()
    second = base.with_config()

    first.env["RANGER_TEST"] = "first"
    first.skills.append("use plain language")

    assert base.env == second.env == {"RANGER_TEST": "base"}
    assert base.skills == second.skills == ["write brief reports"]


def test_configured_copy_owns_mutable_overrides(tmp_path):
    env = {"RANGER_TEST": "override"}
    skills = ["write brief reports"]
    original = Ranger(skills=tmp_path)
    assert original.with_config().skills == tmp_path

    copy = original.with_config(env=env, skills=skills)
    env["RANGER_TEST"] = "edited"
    skills.clear()

    assert copy.env == {"RANGER_TEST": "override"}
    assert copy.skills == ["write brief reports"]


def test_configured_copies_resolve_model_for_their_backend(monkeypatch):
    monkeypatch.delenv("RANGER_MODEL", raising=False)
    opencode = Ranger()
    codex = opencode.with_config(backend="codex")

    assert opencode.model == DEFAULT_MODEL
    assert codex.model is None
    assert codex.with_config(backend="opencode").model == DEFAULT_MODEL

    explicit = opencode.with_config(model="custom/model")
    assert explicit.with_config(backend="codex").model == "custom/model"
    assert explicit.with_config(model=None).model == DEFAULT_MODEL

    monkeypatch.setenv("RANGER_MODEL", "env/model")
    assert explicit.with_config(model=None).model == "env/model"
    assert explicit.model == "custom/model"


@pytest.mark.parametrize("env_model", [None, "env/model"])
def test_per_call_none_resolves_opencode_default_without_mutating_agent(monkeypatch, env_model):
    if env_model is None:
        monkeypatch.delenv("RANGER_MODEL", raising=False)
    else:
        monkeypatch.setenv("RANGER_MODEL", env_model)
    agent = Ranger(backend="codex", model="custom/model")
    response = subprocess.CompletedProcess([], 0, stdout="ok", stderr="")

    with mock.patch("rangers._run_contained", return_value=response) as run:
        agent.ask("hello", backend="opencode", model=None)

    argv = run.call_args.args[0]
    assert argv[argv.index("--model") + 1] == (env_model or DEFAULT_MODEL)
    assert agent.model == "custom/model"


@pytest.mark.parametrize("timeout", [0, -1, True, float("nan"), float("inf"), "1"])
def test_gate_rejects_invalid_timeout_before_launching(timeout):
    with mock.patch("rangers.subprocess.Popen") as popen:
        with pytest.raises(ValueError, match="timeout must be a positive finite number"):
            Ranger().gate("exit 0", timeout=timeout)

    popen.assert_not_called()


def test_gate_validates_inherited_timeout_before_launching():
    agent = Ranger().with_config(timeout=0)
    with mock.patch("rangers.subprocess.Popen") as popen:
        with pytest.raises(ValueError, match="timeout must be a positive finite number"):
            agent.gate("exit 0")

    popen.assert_not_called()
