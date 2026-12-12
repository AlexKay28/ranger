"""Compare workflows on fresh copies of tasks with a shared verifier."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter

from .results import Result

__all__ = ["evaluate"]


def evaluate(harnesses: Mapping[str, Callable[[Result], object]],
             tasks: Mapping[str, Mapping[str, object]], repetitions: int = 1) -> Result:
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
    for name, run in workflows:
        if not callable(run):
            raise TypeError(f"Harness {name!r} must be callable")

    cases = []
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
        cases.append((name, instruction, setup, verify))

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
    return Result(runs=runs, summaries=summaries)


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
                 elapsed_seconds=None, errors=[])

    def record_error(stage, exc):
        row.errors.append({"stage": stage, "type": type(exc).__name__, "message": str(exc)})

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

        started = perf_counter()
        try:
            report = run(Result(name=task_name, instruction=instruction, cwd=cwd, check=check))
            if isinstance(report, Mapping):
                for field in ("goal_calls", "model_calls"):
                    count = report.get(field)
                    if count is not None and (type(count) is not int or count < 0):
                        raise ValueError(f"{field} must be a non-negative integer or None")
                    row[field] = count
        except Exception as exc:
            record_error("run", exc)
        try:
            row["verified"] = verify_workspace()
        except Exception as exc:
            record_error("verify", exc)
        row["first_pass"] = first_pass
        row["elapsed_seconds"] = perf_counter() - started
        row["passed"] = row.verified is True and not row.errors
    return row


def _summarize(rows):
    passes = sum(row.passed for row in rows)
    summary = Result(runs=len(rows), passes=passes, failures=len(rows) - passes,
                     success_rate=passes / len(rows))
    first_pass = [row.first_pass for row in rows if row.first_pass is not None]
    summary.update(first_passes=sum(first_pass), first_pass_observed=len(first_pass),
                   first_pass_rate=mean(first_pass) if first_pass else None)
    for metric in ("elapsed_seconds", "goal_calls", "model_calls"):
        measured = [row[metric] for row in rows if row[metric] is not None]
        summary[f"mean_{metric}"] = mean(measured) if measured else None
        summary[f"{metric}_observed"] = len(measured)
    return summary
