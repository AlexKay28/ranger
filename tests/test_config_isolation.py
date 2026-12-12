"""Regression tests for issue #94 — config clone isolation and the
model/timeout override seams.

Four pinned behaviors, one per issue bullet:
- `with_config()` clones never share mutable env/skill/rail containers,
  even when EMPTY (the falsy-identity leak the old truthiness copy kept);
- model defaults resolve against the copy's SELECTED backend when the
  backend switches or an explicit choice is cleared with model=None;
- the opencode adapter refuses a None/empty model id BEFORE any argv
  exists (never a bogus `--model None`, never a silent unchosen run);
- an invalid direct gate timeout (non-number or <= 0) raises ValueError
  BEFORE any gate subprocess is spawned.

All subprocess seams are mocked, like the rest of the suite.
"""

import pytest
from unittest import mock

import ranger
from ranger import Ranger, RangerError, DEFAULT_MODEL
from ranger._backends import _BACKEND_CLASSES


def _fake_run(stdout="ok"):
    """Finished-proc stand-in for the harness transport spawn seam."""
    obj = mock.Mock()
    obj.stdout = stdout
    obj.stderr = ""
    obj.returncode = 0

    def communicate(timeout=None):
        return stdout, ""

    obj.communicate = communicate
    return obj


def _codex_run_ok():
    """Codex-shaped output: EMPTY stdout is legal non-answer noise;
    codex runs always parse a JSONL event stream from stdout."""
    return _fake_run(stdout="")


def _gate_proc(returncode=0, out=("", "")):
    """Gate-proc stand-in: communicate() replays one output pair."""
    p = mock.Mock()
    p.returncode = returncode

    def communicate(timeout=None):
        return out

    p.communicate = communicate
    return p


# --------------------------------------------------------------------- #
# 1. clone isolation for the mutable env / skills / rail containers

def test_clone_env_dict_hidden_mutation_even_when_empty():
    """The falsy-identity leak: an EMPTY env dict shared identity
    before; mutations after the clone must stay on their side."""
    base = Ranger(cwd="/tmp/demo")
    base.env = {}
    clone = base.with_config(agent="build")
    assert clone.env is not base.env          # empty dict must copy too
    base.env["LEAK"] = "1"
    assert clone.env == {}                     # original's mutation unseen
    clone.env["CLONE_ONLY"] = "2"
    assert base.env == {"LEAK": "1"}           # clone's mutation unseen


def test_clone_env_overlay_mutation_stays_on_its_side():
    """A NON-empty env overlay copies: post-clone mutations stay put."""
    base = Ranger(cwd="/tmp/demo", env={"A": "1"})
    clone = base.with_config(model="m")
    assert clone.env is not base.env
    base.env["B"] = "2"
    assert clone.env == {"A": "1"}
    clone.env["C"] = "3"
    assert base.env == {"A": "1", "B": "2"}


def test_clone_empty_rail_lists_are_not_shared():
    """Empty allow/deny/env_deny lists copy too — the old truthiness
    check kept their identity, so post-clone appends leaked."""
    base = Ranger(cwd="/tmp/demo")
    base.allow, base.deny, base.env_deny = [], [], []
    clone = base.with_config(model="m")
    for a, b in ((base.allow, clone.allow), (base.deny, clone.deny),
                 (base.env_deny, clone.env_deny)):
        assert a is not b
    base.allow.append("leak/*")
    base.deny.append("leak")
    base.env_deny.append("LEAK")
    assert clone.allow == [] and clone.deny == [] and clone.env_deny == []


def test_clone_skills_mutation_after_clone_is_isolated():
    """A skills LIST copies even when EMPTY; post-clone appends to the
    original never reach the clone."""
    base = Ranger(cwd="/tmp/demo", skills=["haiku"])
    clone = base.with_config(model="m")
    assert clone.skills == ["haiku"]
    base.skills.append("vuln")
    assert clone.skills == ["haiku"]
    empty = Ranger(cwd="/tmp/demo")
    empty.skills = []
    empty_clone = empty.with_config()
    assert empty_clone.skills is not empty.skills
    empty.skills.append("leak")
    assert empty_clone.skills == []


# --------------------------------------------------------------------- #
# 2. model defaults resolve against the SELECTED backend

@pytest.fixture(autouse=True)
def _no_env_model(monkeypatch):
    """Reproducible default resolution: no ambient RANGER_MODEL."""
    monkeypatch.delenv("RANGER_MODEL", raising=False)


def test_with_config_backend_switch_does_not_inherit_default():
    """Switching the backend re-resolves the model against the COPY's
    backend: codex inherits None (its CLI picks its own default),
    opencode keeps the package default."""
    base = Ranger(cwd="/tmp/demo")   # opencode, no explicit model
    assert base.model == DEFAULT_MODEL
    codex_clone = base.with_config(backend="codex")
    assert codex_clone.backend == "codex"
    assert codex_clone.model is None          # NOT opencode's default
    oc_clone = base.with_config(agent="build")
    assert oc_clone.model == DEFAULT_MODEL   # same backend, same default


def test_with_config_model_none_clears_explicit_choice():
    """with_config(model=None) is the explicit CLEAR: the copy falls to
    the selected backend's own default, never a stale explicit id."""
    opencode = Ranger(model="explicit/m", cwd="/tmp/demo")
    cleared = opencode.with_config(model=None)
    assert cleared.model == DEFAULT_MODEL
    with mock.patch("ranger._engine._Popen",
                    return_value=_fake_run()) as m:
        cleared.ask("x")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--model") + 1] == DEFAULT_MODEL
    codex = Ranger(model="explicit/m", backend="codex", cwd="/tmp/demo")
    codex_cleared = codex.with_config(model=None)
    assert codex_cleared.model is None
    with mock.patch("ranger._engine._Popen",
                    return_value=_codex_run_ok()) as m:
        codex_cleared.ask("x")
    assert "-m" not in m.call_args.args[0]   # codex keeps its own default


def test_per_call_backend_switch_resolves_selected_backend_model():
    """Per-call backend switches obey the same law: opencode->codex
    never carries the opencode default, codex->opencode gets one."""
    oc = Ranger(cwd="/tmp/demo")             # opencode, default model
    with mock.patch("ranger._engine._Popen",
                    return_value=_codex_run_ok()) as m:
        oc.ask("x", backend="codex")
    assert "-m" not in m.call_args.args[0]   # no opencode default smuggled
    cx = Ranger(backend="codex", cwd="/tmp/demo")
    with mock.patch("ranger._engine._Popen", return_value=_fake_run()) as m:
        cx.ask("x", backend="opencode")
    cmd = m.call_args.args[0]
    assert cmd[cmd.index("--model") + 1] == DEFAULT_MODEL


# --------------------------------------------------------------------- #
# 3. None never reaches the opencode argv

def _oc_opts(model):
    """Resolved-options dict for the opencode adapter's build_cmd."""
    return {"model": model, "cwd": None, "timeout": 600.0, "auto": True,
            "session": None, "agent": None, "mode": None, "title": None,
            "thinking": False, "stats": False, "dry_run": False}


def test_opencode_adapter_refuses_none_model_before_argv():
    """model=None/"" refuse at build_cmd — no bogus --model value can
    ever exist, because no argv is built at all."""
    adapter = _BACKEND_CLASSES["opencode"]()
    for bad in (None, ""):
        with pytest.raises(RangerError, match="no model id"):
            adapter.build_cmd(_oc_opts(bad), "task", [])
    with pytest.raises(RangerError):
        adapter.build_cmd(
            {**_oc_opts("m"), "model": None}, "task", [])


def test_opencode_adapter_non_str_model_still_refuses():
    """A non-str keeps refusing loudly (the TypeError today's spawn
    seam already raised — same refusal, earlier)."""
    adapter = _BACKEND_CLASSES["opencode"]()
    for bad in (3, 1.5):
        with pytest.raises(TypeError):
            adapter.build_cmd(_oc_opts(bad), "task", [])


# --------------------------------------------------------------------- #
# 4. invalid direct gate timeouts refuse BEFORE any spawn

@pytest.mark.parametrize("bad", [0, -1, -0.5, "10", True])
def test_gate_invalid_timeout_raises_before_spawn(bad):
    """A non-number or <= 0 timeout on a direct gate() call raises
    ValueError before any subprocess exists (never an orphan)."""
    agent = Ranger(cwd="/tmp/demo")
    with mock.patch("ranger._loops.subprocess.Popen") as spawn, \
         mock.patch("ranger._engine._Popen") as run_spawn:
        with pytest.raises(ValueError, match="gate timeout"):
            agent.gate("sleep 5", timeout=bad)
    spawn.assert_not_called()
    run_spawn.assert_not_called()


@pytest.mark.parametrize("good", [None, 1, 0.5, 600.0])
def test_gate_valid_timeouts_still_reach_the_spawn(good):
    """None (instance default) and positive numbers keep spawning."""
    agent = Ranger(cwd="/tmp/demo")
    with mock.patch("ranger._loops.subprocess.Popen",
                    return_value=_gate_proc(returncode=0)) as spawn:
        assert agent.gate("true", timeout=good) is True
    assert spawn.call_count == 1


def test_loop_gate_seam_shares_the_timeout_guard():
    """The loop twins ride the same guard: _gate_evidence (the until/
    resolve gate seam) refuses an invalid timeout before spawning."""
    agent = Ranger(cwd="/tmp/demo")
    with mock.patch("ranger._loops.subprocess.Popen") as spawn:
        with pytest.raises(ValueError, match="gate timeout"):
            agent._gate_evidence("sleep 5", timeout="soon")
    spawn.assert_not_called()
