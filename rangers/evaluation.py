"""Compare workflows on fresh copies of tasks with a shared verifier."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from copy import deepcopy
from math import fsum
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter

from .adapters import ScriptedBackend
from .experiment import Agent, Goal, _amount
from .harness import Harness
from .results import Result

__all__ = ["evaluate", "optimize"]


class Evaluation(Result):
    """JSON-compatible evidence and constrained selection across configurations."""

    def best(self, min_success_rate=1.0, minimize="cost_per_success", *, reported_only=False):
        if _amount(min_success_rate, "min_success_rate") > 1:
            raise ValueError("min_success_rate cannot exceed 1")
        if minimize not in ("cost_per_success", "mean_goal_calls", "mean_elapsed_seconds"):
            raise ValueError("Unsupported selection metric")
        eligible = []
        for name, summary in self.summaries.items():
            if summary.budget_overruns or not summary.passes or summary.success_rate < min_success_rate:
                continue
            if reported_only and summary.cost_source != "reported":
                continue
            if minimize.startswith("mean_") and summary[minimize[5:] + "_observed"] != summary.runs:
                continue
            if summary[minimize] is not None:
                eligible.append(Result(name=name, **summary))
        return min(eligible, key=lambda x: (x[minimize], -x.success_rate, x.name), default=None)

    def feedback(self):
        """Evidence for a harness author, excluding raw prompts, output and exception text."""
        return {"summaries": deepcopy(self.summaries), "cases": [
            dict(configuration=row.harness, task=row.task, repetition=row.repetition,
                 passed=row.passed, first_pass=row.first_pass, cost_usd=row.cost_usd,
                 goal_calls=row.goal_calls, failed_step=row.get("failed_step"),
                 errors=[(e["stage"], e["type"]) for e in row.errors],
                 stop_reason=row.metrics.get("stop_reason"),
                 failed_checks=[a["step"] for a in row.metrics.get("failures", [])
                                if a["kind"] == "gate"])
            for row in self.runs if not row.passed or row.first_pass is False
        ]}


def evaluate(harnesses: Mapping[str, Callable[[Result], object] | Harness],
             tasks: Mapping[str, Mapping[str, object]], repetitions: int = 1, *,
             agents: Mapping[str, Agent | Callable[[Path], Agent]] | None = None) -> Evaluation:
    """Run named workflows against named tasks and return a JSON-safe report.

    Each task provides an ``instruction``, a ``verify(path) -> bool`` function,
    and optionally a ``setup(path)`` function. Each workflow receives a task
    with ``name``, ``instruction``, and a fresh ``cwd`` as a Path. It may
    call ``task.check()`` after its first attempt to record first-pass success.
    The evaluator always checks the final workspace with the shared verifier.

    Return a mapping from a workflow to supply measured ``goal_calls`` or
    ``model_calls`` as non-negative integers. Missing observations stay null.
    """
    if type(repetitions) is not int or repetitions < 1:
        raise ValueError("repetitions must be a positive integer")
    workflows = _named_entries(harnesses, "harnesses")
    if agents is not None:
        workers = _named_entries(agents, "agents")
        for label, factory in workers:
            if isinstance(factory, Agent) and isinstance(factory.backend, ScriptedBackend):
                raise ValueError("Use a factory for stateful scripted agents")
            if not isinstance(factory, Agent) and not callable(factory):
                raise TypeError(f"Invalid agent {label!r}")
    for name, run in workflows:
        if agents is not None and not isinstance(run, Harness):
            raise TypeError("Agent comparisons require Harness definitions")
        if agents is None and not callable(run):
            raise TypeError(f"Harness {name!r} must be callable")

    cases = []
    goals = {}
    for name, spec in _named_entries(tasks, "tasks"):
        if not isinstance(spec, Mapping):
            raise TypeError(f"Task {name!r} must be a mapping")
        instruction = spec.get("instruction")
        setup = spec.get("setup")
        verify = spec.get("verify")
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError(f"Task {name!r} needs a nonblank instruction")
        if setup is not None and not callable(setup):
            raise TypeError(f"Task {name!r} setup must be callable")
        if not callable(verify):
            raise TypeError(f"Task {name!r} verify must be callable")
        if agents is not None:
            goals[name] = Goal(instruction, spec.get("checks", ()))
        cases.append((name, instruction, setup, verify))

    if agents is not None:
        workflows = [(f"{name}/{label}", _bind(harness, factory, goals))
                     for name, harness in workflows for label, factory in workers]
        if len(dict(workflows)) != len(workflows):
            raise ValueError("Ambiguous harness/agent names")

    runs = []
    summaries = {}
    for name, run in workflows:
        rows = [
            _run_case(name, run, task_name, instruction, setup, verify, repetition)
            for task_name, instruction, setup, verify in cases
            for repetition in range(1, repetitions + 1)
        ]
        summaries[name] = _summarize(rows)
        runs.extend(rows)
    return Evaluation(runs=runs, summaries=summaries)


def _bind(harness, factory, goals):
    def run(task):
        agent = factory if isinstance(factory, Agent) else factory(task.cwd)
        if not isinstance(agent, Agent):
            raise TypeError("Agent factories must return Agent instances")
        return harness.run(replace(agent, cwd=task.cwd), goals[task.name],
                           after_first_goal=task.observe_first, pretty=False)
    return run


def _named_entries(mapping, label):
    if not isinstance(mapping, Mapping) or not mapping:
        raise ValueError(f"{label} must be a nonempty mapping")
    entries = list(mapping.items())
    if any(not isinstance(name, str) or not name.strip() for name, _ in entries):
        raise ValueError(f"{label} names must be nonblank strings")
    return entries


def _run_case(name, run, task_name, instruction, setup, verify, repetition):
    row = Result(harness=name, task=task_name, repetition=repetition, passed=False,
                 verified=None, first_pass=None, goal_calls=None, model_calls=None,
                 elapsed_seconds=None, cost_usd=None, cost_source="unavailable", metrics={}, errors=[])

    def record_error(stage, exc):
        row.errors.append({"stage": stage, "type": type(exc).__name__, "message": str(exc)})

    def account(metrics):
        row["metrics"] = metrics
        for field in ("goal_calls", "model_calls", "cost_usd", "cost_source"):
            row[field] = metrics[field]

    with TemporaryDirectory(prefix="rangers-eval-") as directory:
        cwd = Path(directory)
        if setup is not None:
            try:
                setup(cwd)
            except Exception as exc:
                record_error("setup", exc)
                return row

        def verify_workspace():
            passed = verify(cwd)
            if type(passed) is not bool:
                raise TypeError("verify must return True or False")
            return passed

        first_check = True
        first_pass = None

        def check():
            nonlocal first_check, first_pass
            capture = first_check
            first_check = False
            passed = verify_workspace()
            if capture:
                first_pass = passed
            return passed

        def observe_first():
            # A broken diagnostic must not prevent the subsequent repair.
            try:
                check()
            except Exception as exc:
                record_error("first_verify", exc)

        started = perf_counter()
        try:
            report = run(Result(name=task_name, instruction=instruction, cwd=cwd, check=check,
                                observe_first=observe_first))
            if hasattr(report, "metrics"):
                account(report.metrics)
                row["failed_step"] = report.failed_step
                row["achieved"] = report.achieved
            elif isinstance(report, Mapping):
                if report.get("cost_usd") is not None:
                    _amount(report["cost_usd"], "cost_usd")
                    source = report.get("cost_source", "estimated")
                    if source not in ("reported", "estimated"):
                        raise ValueError("Expected reported or estimated cost")
                    row.update(cost_usd=report["cost_usd"], cost_source=source)
                for field in ("goal_calls", "model_calls"):
                    count = report.get(field)
                    if count is not None and (type(count) is not int or count < 0):
                        raise ValueError(f"{field} must be a non-negative integer or None")
                    row[field] = count
        except Exception as exc:
            if hasattr(exc, "metrics"):
                account(exc.metrics)
            record_error("run", exc)
        try:
            row["verified"] = verify_workspace()
        except Exception as exc:
            record_error("verify", exc)
        row["first_pass"] = first_pass
        row["elapsed_seconds"] = perf_counter() - started
        row["passed"] = row.verified is True and row.get("achieved", True) is True and not row.errors
    return row


def _summarize(rows):
    passes = sum(row.passed for row in rows)
    summary = Result(budget_overruns=sum(bool(row.metrics.get("over_budget")) for row in rows),
                     runs=len(rows), passes=passes, failures=len(rows) - passes,
                     success_rate=passes / len(rows))
    first_pass = [row.first_pass for row in rows if row.first_pass is not None]
    summary.update(first_passes=sum(first_pass), first_pass_observed=len(first_pass),
                   first_pass_rate=mean(first_pass) if first_pass else None)
    for metric in ("elapsed_seconds", "goal_calls", "model_calls"):
        measured = [row[metric] for row in rows if row[metric] is not None]
        summary[f"mean_{metric}"] = mean(measured) if measured else None
        summary[f"{metric}_observed"] = len(measured)
    costs = [row.cost_usd for row in rows if row.cost_usd is not None]
    summary["cost_observed"] = len(costs)
    complete = len(costs) == len(rows)
    summary["total_cost_usd"] = fsum(costs) if complete else None
    summary["cost_per_success"] = summary.total_cost_usd / passes if complete and passes else None
    sources = {row.cost_source for row in rows} - {"no_calls"}
    summary["cost_source"] = next((s for s in ("unavailable", "estimated", "offline", "reported")
                                   if s in sources), "no_calls")
    return summary


def optimize(harnesses, *, agents, tasks, holdout, propose, rounds=1,
             repetitions=1, min_success_rate=1.0, minimize="cost_per_success",
             reported_only=False):
    """Compare proposed variants on development tasks, then test one frozen winner.

    The caller owns proposal generation. Only development evidence goes to propose.
    The held-out result is never used to re-rank the candidates.
    """
    if type(rounds) is not int or rounds < 0 or not callable(propose):
        raise ValueError("Expected nonnegative rounds and a proposal callback")
    if _amount(min_success_rate, "min_success_rate") > 1:
        raise ValueError("min_success_rate cannot exceed 1")
    if minimize not in ("cost_per_success", "mean_goal_calls", "mean_elapsed_seconds"):
        raise ValueError("Unsupported selection metric")
    candidates = dict(_named_entries(harnesses, "harnesses"))
    workers = dict(_named_entries(agents, "agents"))
    validation = dict(_named_entries(holdout, "holdout"))
    if validation.keys() & tasks.keys():
        raise ValueError("Use distinct task names for development and holdout")
    for spec in validation.values():
        Goal(spec["instruction"], spec["checks"])
        if not callable(spec["verify"]) or (spec.get("setup") is not None
                                            and not callable(spec["setup"])):
            raise ValueError("Invalid holdout task")
    development = evaluate(candidates, tasks, repetitions, agents=workers)
    for _ in range(rounds):
        additions = dict(_named_entries(propose(development.feedback()), "proposals"))
        if additions.keys() & candidates.keys():
            raise ValueError("Give each proposed harness a new name")
        pairs = {f"{name}/{worker}" for name in additions for worker in workers}
        if pairs & development.summaries.keys():
            raise ValueError("Ambiguous harness/agent names")
        trial = evaluate(additions, tasks, repetitions, agents=workers)
        candidates.update(additions)
        development.runs.extend(trial.runs)
        development.summaries.update(trial.summaries)

    winner = development.best(min_success_rate, minimize, reported_only=reported_only)
    if winner is None:
        return Result(development=development, selected=None, holdout=None, passed=False)
    name, worker = next((name, worker) for name in candidates for worker in workers
                        if f"{name}/{worker}" == winner.name)
    final = evaluate({name: candidates[name]}, validation, repetitions, agents={worker: workers[worker]})
    accepted = final.best(min_success_rate, minimize, reported_only=reported_only) is not None
    return Result(development=development, selected=winner, holdout=final, passed=accepted)
