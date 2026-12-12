"""Portable, versioned JSON definitions. Loading never executes their contents."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .config import _validate_timeout
from .experiment import Agent, Pricing, _load, _save


@dataclass(frozen=True)
class AgentBundle:
    """A portable worker configuration with named, inline Markdown skills."""

    agent: Agent
    skills: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.agent, Agent) or not isinstance(self.agent.backend, str):
            raise TypeError("Bundle a named backend, then bind scripted fixtures locally")
        if self.agent.cwd is not None:
            raise ValueError("Set cwd with bind() on the destination machine")
        _validate_timeout(self.agent.timeout)
        if not self.agent.backend.strip():
            raise ValueError("Expected a backend name")
        if type(self.agent.auto) is not bool or self.agent.effort not in ("low", "medium", "high"):
            raise ValueError("Invalid auto or effort setting")
        if not isinstance(self.skills, Mapping) or any(
            not isinstance(value, str) or not value.strip()
            for pair in self.skills.items() for value in pair
        ):
            raise ValueError("Skills must map nonempty names to Markdown text")
        object.__setattr__(self, "skills", MappingProxyType(dict(self.skills)))

    def bind(self, **overrides) -> Agent:
        """Create a worker, applying local configuration and appending the skills."""
        agent = replace(self.agent, **overrides)
        sections = [agent.system] if agent.system else []
        sections.extend(f"## {name}\n{text}" for name, text in self.skills.items())
        return replace(agent, system="\n\n".join(sections))

    def save(self, path: str | Path) -> None:
        """Write a new JSON file. Review system and skill text for secrets."""
        config = asdict(self.agent)
        del config["cwd"]
        _save(path, "agent", {"agent": config, "skills": dict(self.skills)})

    @classmethod
    def load(cls, path: str | Path) -> AgentBundle:
        """Read a bundle without invoking a backend or resolving skill paths."""
        data = _load(path, "agent", {"agent", "skills"})
        config = data["agent"]
        expected = {item.name for item in fields(Agent)} - {"cwd"}
        if not isinstance(config, dict) or config.keys() != expected:
            raise ValueError("Invalid portable agent configuration")
        if config.get("pricing") is not None:
            config["pricing"] = Pricing(**config["pricing"])
        return cls(Agent(**config), data["skills"])
