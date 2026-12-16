"""Summarize recorded outcomes without executing stored instructions."""

import json

from . import Budget, Harness, Step


def _replay(trace):
    plan = trace["plan"]
    budget = Budget(max_attempts=plan["max_attempts"], max_seconds=plan.get("total_timeout"),
                    max_cost=plan.get("max_cost"), max_call_cost=plan.get("max_call_cost"))
    harness = Harness(*(Step(**step) for step in plan["steps"]), budget=budget,
                      strategy=plan.get("strategy", ""), version=plan.get("version", ""),
                      final_checks=plan.get("final_checks", ()))
    return harness.replay_trace(trace)


def _advice(achieved, reason, last):
    if achieved:
        return "Recorded checks passed. Verify on held-out tasks before changing models."
    if reason == "host_stop":
        return "The host stopped further work and the required checks still failed."
    if reason == "max_cost":
        return "Check the remaining budget and the amount reserved per call."
    if reason == "total_timeout":
        return "Inspect elapsed time for slow checks and worker calls."
    if last.get("kind") == "goal":
        return "Inspect the worker error and backend configuration."
    if last.get("code") is None:
        return "The check has no exit code. Inspect timeouts and execution errors."
    if last["step"].startswith("final_check:"):
        return "A final check failed. Inspect whether a later edit broke an earlier requirement."
    if reason == "max_attempts":
        return "The shared attempt budget ran out. Inspect which steps used the calls."
    return "The gate still failed. Reproduce the failing check and inspect its output."


def explain(path):
    text = path.read_text(encoding="utf-8").strip()
    try:
        record = json.loads(text)
    except json.JSONDecodeError:
        # A metrics log appends one complete object per line.
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
        if not records or any(not isinstance(row, dict) or "actions" not in row for row in records):
            raise ValueError("Expected a trace or metrics JSONL")
        record = records[-1]
    if not isinstance(record, dict):
        raise ValueError("Expected a trace or metrics object")
    if "plan" in record:
        result = _replay(record)
        metrics = getattr(result, "metrics", {})
        actions = result.events
        achieved, reason = result.achieved, result.get("stop_reason")
        calls = result.iterations
        source = "trace"
    else:
        metrics = record
        achieved, reason = record["achieved"], record["stop_reason"]
        actions, calls = record["actions"], record["goal_calls"]
        source = "metrics"
        if (type(achieved) is not bool or not isinstance(actions, list) or not actions
                or type(calls) is not int or calls != sum(a["kind"] == "goal" for a in actions)):
            raise ValueError("Invalid run metrics")
    last = actions[-1]
    return dict(source=source, run_id=record["run_id"], achieved=achieved,
                stop_reason=reason, goal_calls=calls, last_step=last["step"],
                last_action=last["kind"], exit_code=last.get("code"),
                cost_usd=metrics.get("cost_usd"), cost_source=metrics.get("cost_source"),
                advice=_advice(achieved, reason, last))
