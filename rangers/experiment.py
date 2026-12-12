"""Portable agent definitions, acceptance criteria, and run accounting."""

from __future__ import annotations

import hashlib
import json
import math
from math import fsum
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from .adapters import ScriptedBackend
from .results import Result


def _amount(value, label, *, positive=False):
    if (type(value) not in (int, float) or not math.isfinite(value)
            or value < 0 or (positive and value == 0)):
        raise ValueError(f"{label} must be finite and {'positive' if positive else 'nonnegative'}")
    return Decimal(str(value))


@dataclass(frozen=True)
class Budget:
    """Global goal, time, and optional USD admission limits."""

    max_attempts: int = 3
    max_seconds: float | None = None
    max_cost: float | None = None
    max_call_cost: float | None = None

    def __post_init__(self):
        if type(self.max_attempts) is not int or self.max_attempts < 0:
            raise ValueError("max_attempts must be a nonnegative integer")
        if self.max_seconds is not None:
            _amount(self.max_seconds, "max_seconds", positive=True)
        if self.max_cost is not None:
            _amount(self.max_cost, "max_cost")
            _amount(self.max_call_cost, "max_call_cost", positive=True)
        elif self.max_call_cost is not None:
            raise ValueError("max_call_cost requires max_cost")


@dataclass(frozen=True)
class Goal:
    """A task description and repeatable, host-controlled acceptance checks."""

    description: str
    checks: Iterable[str]

    def __post_init__(self):
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("Goal needs a description")
        if isinstance(self.checks, str):
            raise TypeError("Pass checks as a sequence of commands")
        checks = tuple(self.checks)
        if not checks or any(not isinstance(c, str) or not c.strip() for c in checks):
            raise ValueError("Goal needs nonempty acceptance checks")
        object.__setattr__(self, "checks", checks)


@dataclass(frozen=True)
class Pricing:
    """Estimated USD per million input, output and cached input tokens."""

    input: float
    output: float
    cached_input: float | None = None

    def __post_init__(self):
        for name in ("input", "output", "cached_input"):
            if name != "cached_input" or self.cached_input is not None:
                _amount(getattr(self, name), name)

    def estimate(self, usage):
        incoming, outgoing = usage.get("input_tokens"), usage.get("output_tokens")
        cached = usage.get("cached_input_tokens")
        if incoming is None or outgoing is None:
            return None
        if self.cached_input is not None and cached is None:
            return None
        cached = cached or 0
        if cached > incoming:
            return None
        rate = self.input if self.cached_input is None else self.cached_input
        input_cost = ((incoming - cached) * Decimal(str(self.input)) + cached * Decimal(str(rate)))
        return input_cost / 1_000_000, outgoing * Decimal(str(self.output)) / 1_000_000


@dataclass(frozen=True)
class Agent:
    """Interchangeable worker configuration. Each run creates a fresh Ranger."""

    model: str
    system: str = ""
    backend: str | ScriptedBackend = "opencode"
    effort: str = "medium"
    cwd: str | Path | None = None
    timeout: float = 600
    auto: bool = True
    pricing: Pricing | None = None
    estimated_call_usd: float | None = None

    def __post_init__(self):
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("Agent needs an explicit model")
        if not isinstance(self.system, str):
            raise TypeError("system must be text")
        if self.pricing is not None and not isinstance(self.pricing, Pricing):
            raise TypeError("pricing must be Pricing")
        if self.estimated_call_usd is not None:
            _amount(self.estimated_call_usd, "estimated_call_usd")

    def _worker(self):
        from .agent import Ranger

        return Ranger(model=self.model, backend=self.backend, cwd=self.cwd, effort=self.effort,
                      timeout=self.timeout, auto=self.auto, stats=True, pretty=False, memory=False)


_TOKEN_FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens", "reasoning_tokens")


def fingerprint(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class Meter:
    """Account for each dispatch, including failed attempts. Never infer free usage."""

    def __init__(self, worker, definition, plan, run_id):
        self.definition = definition
        self.actions = []
        self.spent = Decimal(0)
        self.plan = plan
        self.run_id = run_id
        backend = getattr(worker, "backend", None)
        self.scripted = isinstance(backend, ScriptedBackend)
        def label(name):
            value = getattr(worker, name, None)
            return value if isinstance(value, str) else None

        self.identity = {
            "backend": "scripted" if self.scripted else backend if isinstance(backend, str) else None,
            "model": label("model"),
            "effort": label("effort"),
            "system_hash": fingerprint(definition.system) if definition else None,
        }

    def permits(self):
        cap = self.plan.get("max_cost")
        if cap is None:
            return True
        reserve = Decimal(str(self.plan["max_call_cost"]))
        if self.definition and self.definition.estimated_call_usd is not None:
            reserve = max(reserve, Decimal(str(self.definition.estimated_call_usd)))
        return self.spent + reserve <= Decimal(str(cap))

    def observe(self, request, elapsed, last, code=None, error=None):
        row = dict(step=request["step"], kind=request["kind"], attempt=request["attempt"],
                   elapsed_seconds=elapsed, error=error)
        self.actions.append(row)
        if request["kind"] == "gate":
            row["code"] = code
            return
        last = last if isinstance(last, dict) and not error else {}
        for field in (*_TOKEN_FIELDS, "tool_calls", "model_calls", "compactions"):
            value = last.get(field)
            row[field] = value if type(value) is int and value >= 0 else None
        if self.scripted:
            row["model_calls"] = 0
        row["prompt_chars"] = last.get("prompt_chars", len(request["instruction"]))
        row["response_chars"] = last.get("chars")
        cost = last.get("cost_usd")
        if type(cost) in (float, int) and math.isfinite(cost) and cost >= 0:
            amount = Decimal(str(cost))
            source = "reported"
        else:
            agent = self.definition
            breakdown = agent.pricing.estimate(row) if agent and agent.pricing else None
            amount = None
            if breakdown is not None:
                amount = sum(breakdown)
                row.update(input_cost_usd=float(breakdown[0]), output_cost_usd=float(breakdown[1]))
            if amount is None and agent and agent.estimated_call_usd is not None:
                amount = Decimal(str(agent.estimated_call_usd))
            source = "estimated" if amount is not None else "unavailable"
            if self.scripted and amount is None:
                amount, source = Decimal(0), "offline"
        row.update(cost_usd=float(amount) if amount is not None else None, cost_source=source)
        # Estimates and missing charges never release an unused reservation.
        reserve = Decimal(str(self.plan.get("max_call_cost", 0)))
        self.spent += amount if source == "reported" else max(amount or Decimal(0), reserve)

    def summary(self, achieved, elapsed, reason):
        goals = [a for a in self.actions if a["kind"] == "goal"]
        gates = [a for a in self.actions if a["kind"] == "gate"]

        def total(field):
            values = [g[field] for g in goals]
            if None in values:
                return None
            return fsum(values) if field.endswith("_usd") else sum(values)

        sources = {g["cost_source"] for g in goals}
        source = next((s for s in ("unavailable", "estimated", "reported", "offline")
                       if s in sources), "no_calls")
        failures = [a for a in self.actions if a["error"] or a.get("code", 0) != 0]
        cost = total("cost_usd")
        recovered = {a["step"] for a in failures if a["kind"] == "gate"} & {
            g["step"] for g in gates if g["code"] == 0}
        generated = total("output_tokens")
        seconds = sum(g["elapsed_seconds"] for g in goals)
        return Result(run_id=self.run_id, plan_hash=fingerprint(self.plan),
                      version=self.plan.get("version"), agent=self.identity,
                      achieved=achieved, stop_reason=reason, elapsed_seconds=elapsed,
                      goal_calls=len(goals), gate_calls=len(gates), model_calls=total("model_calls"),
                      tool_calls=total("tool_calls"), compactions=total("compactions"),
                      recovered_steps=sorted(recovered),
                      output_tokens_per_second=generated / seconds if seconds and generated is not None else None,
                      retries=sum(g["attempt"] > 1 for g in goals),
                      tokens={key: total(key) for key in _TOKEN_FIELDS},
                      cost_usd=cost, cost_source=source, failures=failures, actions=self.actions,
                      budget_debit_usd=float(self.spent) if "max_cost" in self.plan else None,
                      over_budget="max_cost" in self.plan and self.spent > Decimal(str(self.plan["max_cost"])))


def attach_metrics(result, metrics):
    # Keep bare-event replay equality and the original Result mapping contract.
    result.metrics = Result(metrics)
    result.cost_usd = metrics["cost_usd"]
    result.tokens = metrics["tokens"]
    result.duration = metrics["elapsed_seconds"]
    result.failures = metrics["failures"]
    result.attempts = metrics["goal_calls"]
