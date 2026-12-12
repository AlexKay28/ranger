"""Validate settings and resolve defaults for the selected backend."""

from __future__ import annotations

import math
import os

DEFAULT_MODEL = "openrouter/anthropic/claude-sonnet-4.5"


# Settings every run accepts as a per-call override.
_RUN_KEYS = (
    "model", "timeout", "retries", "env", "auto", "mode", "title",
    "pretty", "memory", "skills", "effort", "stats", "backend", "memory_budget",
)


def _configuration_error(name: str, value: object, requirement: str) -> ValueError:
    """Build a consistent, actionable invalid-run-option error."""
    return ValueError(
        f"{name} must be {requirement}, got {value!r}. "
        f"Pass a valid {name}= value when creating Ranger or on the call."
    )


def _validate_timeout(timeout: object) -> None:
    if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout) or timeout <= 0):
        raise _configuration_error("timeout", timeout, "a positive finite number of seconds")


def _validate_run_configuration(timeout: object, retries: object,
                                memory_budget: object) -> None:
    """Reject values that would otherwise fail late inside a harness run."""
    _validate_timeout(timeout)
    if (not isinstance(retries, int) or isinstance(retries, bool) or retries < 0):
        raise _configuration_error("retries", retries, "a non-negative integer")
    if (not isinstance(memory_budget, int) or isinstance(memory_budget, bool)
            or memory_budget < 0):
        raise _configuration_error("memory_budget", memory_budget,
                                   "a non-negative integer (0 disables recall)")


def _resolve_model(model: str | None, backend: str) -> str | None:
    if model is not None:
        return model
    return os.environ.get("RANGER_MODEL") or (DEFAULT_MODEL if backend == "opencode" else None)
