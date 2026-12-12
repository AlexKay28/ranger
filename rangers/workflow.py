"""Deterministic dependency scheduling over verified Ranger runs."""

from __future__ import annotations

from dataclasses import dataclass
from graphlib import TopologicalSorter
from math import fsum
from pathlib import Path
from typing import Iterable

from .experiment import Agent, Goal
from .harness import Harness, Step
from .results import Result


@dataclass(frozen=True)
class Job:
    """One bounded run. Dependencies exchange artifacts through the workspace."""

    name: str
    agent: Agent
    harness: Harness
    goal: Goal
    depends_on: Iterable[str] = ()

    def __post_init__(self):
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("A job needs a name")
        if not isinstance(self.agent, Agent) or not isinstance(self.harness, Harness):
            raise TypeError("Expected an Agent and a Harness")
        if not isinstance(self.goal, Goal):
            raise TypeError("Expected a Goal")
        if isinstance(self.depends_on, str):
            raise TypeError("Pass depends_on as a sequence of job names")
        names = tuple(self.depends_on)
        if any(not isinstance(n, str) or not n.strip() for n in names) or len(set(names)) != len(names):
            raise ValueError("Dependencies must be distinct job names")
        object.__setattr__(self, "depends_on", names)


class Workflow:
    """Validate a graph up front and run ready jobs sequentially in stable order."""

    def __init__(self, *jobs: Job):
        if not jobs or not all(isinstance(job, Job) for job in jobs):
            raise ValueError("Supply at least one Job")
        by_name = {job.name: job for job in jobs}
        if len(by_name) != len(jobs):
            raise ValueError("Duplicate job names")
        graph = TopologicalSorter()
        for job in jobs:
            graph.add(job.name)
        for job in jobs:
            missing = set(job.depends_on).difference(by_name)
            if missing:
                raise ValueError(f"Unknown dependencies for {job.name}: {sorted(missing)}")
            graph.add(job.name, *job.depends_on)
        self._jobs = tuple(by_name[name] for name in graph.static_order())

    def preflight(self) -> dict:
        """Return each worker's offline report in execution order."""
        return {job.name: job.harness.preflight(job.agent, job.goal) for job in self._jobs}

    def run(self, *, log_path: str | Path | None = None) -> Result:
        """Run independent branches, block failed descendants and check for regressions.

        Each job owns its budget. Backend exceptions propagate as in Harness.run.
        """
        self.preflight()
        runs, blocked, checks = {}, {}, {}
        for job in self._jobs:
            missing = [n for n in job.depends_on if n in blocked or not runs[n].achieved]
            if missing:
                blocked[job.name] = missing
                continue
            runs[job.name] = job.harness.run(job.agent, job.goal, log_path=log_path)

        # Later workers can invalidate an earlier job. Recheck its contract
        # without granting any new worker attempts or repeating intermediate steps.
        for job in self._jobs:
            if job.name in blocked or not runs[job.name].achieved:
                continue
            plan = job.harness.for_goal(job.goal).plan()
            steps = [Step(f"verify-{i}", "Verify", command, 0)
                     for i, command in enumerate(plan["final_checks"], 1)]
            checks[job.name] = Harness(*steps, total_timeout=plan.get("total_timeout")).run(job.agent)

        costs = [run.cost_usd for run in runs.values()]
        return Result(achieved=len(checks) == len(self._jobs) and all(c.achieved for c in checks.values()),
                      runs=runs, blocked=blocked, checks=checks,
                      attempts=sum(run.attempts for run in runs.values()),
                      cost_usd=None if None in costs else fsum(costs))
