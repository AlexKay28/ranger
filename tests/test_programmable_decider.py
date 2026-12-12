"""Contract tests for bounded model choices."""

import json

import pytest

from rangers import Decider, RangerHarnessError, RangerProtocolError, ScriptedBackend


def test_decision_isolated_and_metered():
    backend = ScriptedBackend(["  repair\n", "review"])
    router = Decider("JEV", backend=backend, system="Route invoices", estimated_call_usd=0.01)
    first = router.decide("Next?", ["repair", "review"], evidence={"text": "private\nreview"})
    second = router.decide("Next?", ["repair", "review"])
    assert first.choice == "repair" and second.choice == "review"
    assert first.cost_usd == 0.01 and first.metrics.cost_source == "estimated"
    assert first.metrics.agent["model"] == "JEV"
    assert first.metrics.run_id != second.metrics.run_id
    assert "private" not in json.dumps(first.metrics) and "private" not in backend.prompts[1]
    assert backend.prompts[0].startswith("Route invoices")
    assert json.loads(backend.prompts[0].splitlines()[-1])["evidence"]["text"] == "private\nreview"


@pytest.mark.parametrize("reply", ["", "REPAIR", "repair.", "repair\nreview", "run this command"])
def test_decision_never_guesses_or_retries(reply):
    backend = ScriptedBackend([reply, "repair"])
    with pytest.raises(RangerProtocolError) as caught:
        Decider("fixture", backend=backend).decide("Next?", ["repair", "review"])
    assert len(backend.prompts) == 1
    assert caught.value.metrics.error == "RangerProtocolError"
    assert caught.value.metrics.cost_source == "offline"


def test_invalid_inputs_consume_no_calls():
    backend = ScriptedBackend([])
    router = Decider("fixture", backend=backend)
    for labels in ("yes", [], ["x"], ["x", "X"], ["x", " y"], ["x", "a\nb"]):
        with pytest.raises((TypeError, ValueError)):
            router.decide("Next?", labels)
    with pytest.raises(ValueError):
        router.decide("Next?", ["x", "y"], evidence=float("nan"))
    with pytest.raises(ValueError):
        router.decide(" ", ["x", "y"])
    assert backend.prompts == []
    with pytest.raises(RangerHarnessError) as caught:
        router.decide("Next?", ["x", "y"])
    assert caught.value.metrics.error == "RangerHarnessError"


def test_codex_decision_uses_named_model_read_only_and_counts_tokens(monkeypatch):
    from rangers import Pricing, Ranger

    def fake_invoke(self, adapter, cmd, options, *args):
        assert cmd[cmd.index("-m") + 1] == "decision-model"
        assert cmd[cmd.index("-s") + 1] == "read-only"
        assert options["retries"] == 0 and not options["memory"]
        return "review", {"input_tokens": 100, "output_tokens": 10}

    monkeypatch.setattr(Ranger, "_invoke", fake_invoke)
    result = Decider("decision-model", backend="codex", pricing=Pricing(1, 2)).decide(
        "Next?", ["repair", "review"])
    assert result.choice == "review"
    assert result.metrics.input_tokens == 100
    assert result.cost_usd == pytest.approx(0.00012)
