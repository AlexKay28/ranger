"""ranger — agent-as-a-library.

Run the opencode harness headlessly from plain Python code, for agentic-loop
prototyping. No chat, no interactivity: you write code, ranger runs the agent.

Live progress: every command prints a colored step line with a spinner and
elapsed clock (▶ … ⠹ 00:12 … ✓) straight to stderr, so returned strings stay
clean. Disable with Ranger(..., pretty=False) or per call (..., pretty=False).

    import rangers

    agent = rangers.Ranger(model="openrouter/anthropic/claude-sonnet-4.5")
    summary = agent.summarize("notes.md")
    path = agent.write("a one-page report on X")
    result = agent.do("rename all *.txt files in data/ to *.md")
    hits = agent.search("where do we parse config files?")
    ok = agent.check("all tests pass")     # bool: YES/NO verdict, never guessed
    tests = agent.gate("python -m pytest -q")  # truthy on success; output on failure

Discover available models and configure runs:

    print(rangers.Ranger.models(match="claude"))

    fast = rangers.Ranger(model="openrouter/google/gemini-2.5-flash")
    smart = rangers.Ranger(model="openrouter/anthropic/claude-sonnet-4.5")

    fast.search("todo items", title="quick scan")       # per-call override
    smart.do("refactor auth", timeout=1800)            # longer leash
    builder = smart.with_config(mode="build")           # configured copy
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ranger import __version__

from .adapters import _BACKEND_CLASSES, _Backend, ScriptedBackend, backends, register_backend
from .adapters import discover_backends
from ._live import progress
from .agent import Ranger
from .bundle import AgentBundle
from .config import DEFAULT_MODEL
from .decider import Decider
from .evaluation import evaluate, optimize
from .experiment import Agent, Budget, Goal, Pricing
from .harness import Harness, Step
from .process import _descendants, _run_contained
from .results import (Result, RangerError, RangerHarnessError, RangerProtocolError,
                      RangerTimeout, _GateResult)
from .terminal import _Spinner
from .workflow import Job, Workflow
from .runtime import Runtime, Session, Event

__all__ = ["Ranger", "Result", "RangerError", "RangerTimeout", "RangerHarnessError",
           "DEFAULT_MODEL", "register_backend", "backends", "default", "ask", "do",
           "check", "gate", "items", "choose", "write", "search",
           "summarize", "goal", "loop", "Harness", "Step",
           "ScriptedBackend", "RangerProtocolError", "evaluate",
           "Agent", "Budget", "Goal", "Pricing", "optimize",
           "AgentBundle", "Decider", "Job", "Workflow", "discover_backends", "progress", "Runtime", "Session", "Event"]

# The module-level verbs make the common one-agent script case read like
# ordinary Python. Assign `rangers.default` to a configured Ranger to replace it.
default: Ranger | None = None


def _default() -> Ranger:
    global default
    if default is None:
        default = Ranger()
    return default


def ask(prompt: str, **ov) -> str:
    """Send a prompt through the default Ranger."""
    return _default().ask(prompt, **ov)


def goal(instruction: str, **ov) -> str:
    """Work on an instruction through the default Ranger."""
    return _default().goal(instruction, **ov)


def loop(instruction: str, gate: str, max_iter: int = 3, **ov) -> Result:
    """Work until a shell gate succeeds through the default Ranger."""
    return _default().loop(instruction, gate, max_iter, **ov)


def summarize(file: str | Path, **ov) -> str:
    """Summarize a file through the default Ranger."""
    return _default().summarize(file, **ov)


def write(task: str, path: str | Path | None = None, **ov) -> str:
    """Write a file through the default Ranger."""
    return _default().write(task, path, **ov)


def do(goal: str, **ov) -> str:
    """Accomplish a filesystem goal through the default Ranger."""
    return _default().do(goal, **ov)


def search(goal: str, **ov) -> str:
    """Search through the default Ranger."""
    return _default().search(goal, **ov)


def check(condition: str, **ov) -> bool:
    """Check a condition through the default Ranger."""
    return _default().check(condition, **ov)


def choose(question: str, options: list[str], **ov) -> str:
    """Choose an option through the default Ranger."""
    return _default().choose(question, options, **ov)


def items(question: str, **ov) -> list[str]:
    """List items through the default Ranger."""
    return _default().items(question, **ov)


def gate(command: str, timeout: float | None = None) -> _GateResult:
    """Run a shell gate through the default Ranger."""
    return _default().gate(command, timeout)
