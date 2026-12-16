"""CLI adapters and deterministic in-process fixtures."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
from collections import deque
from pathlib import Path
from typing import Callable, Iterable

from .results import RangerError, RangerHarnessError, RangerProtocolError, RangerTimeout


_BACKEND_CLASSES: dict[str, type] = {}  # filled after the base + impls


def register_backend(name: str, adapter_cls: type) -> None:
    """Register a harness adapter class under `name`.

    `Ranger(backend=name)` becomes valid immediately after. Custom
    backends live in-process only (they are not persisted by
    `with_config` across program runs unless re-registered).
    """
    if not name or not name.replace("_", "").replace("-", "").isalnum():
        raise ValueError(f"invalid backend name: {name!r}")
    _BACKEND_CLASSES[name] = adapter_cls


def backends() -> list[str]:
    """Names of all registered harness backends, sorted."""
    return sorted(_BACKEND_CLASSES)


def discover_backends(*, require_cost: bool = False, effort: str | None = None) -> dict:
    """Inspect registered CLI adapters on PATH without starting processes.

    Filter for adapter-reported USD or an explicit CLI effort flag. Unknown
    custom capabilities stay unknown. Authentication and models are unchecked.
    """
    if effort not in (None, "low", "high"):
        raise ValueError("effort must be low or high for an explicit CLI flag")
    reports = {}
    for name in backends():
        adapter = _BACKEND_CLASSES[name]
        executable = getattr(adapter, "executable", None)
        reports_cost = getattr(adapter, "reports_cost", None)
        efforts = getattr(adapter, "cli_efforts", ())
        if require_cost and reports_cost is not True:
            continue
        if effort and effort not in efforts:
            continue
        reports[name] = dict(executable=executable, reports_cost=reports_cost,
                             cli_efforts=list(efforts),
                             available=bool(shutil.which(executable)) if executable else None)
    return reports


class _Backend:
    """Base class for harness adapters. See the module docstring above."""

    name = "?"
    install_hint = "install the harness CLI and put it on PATH"
    #: True when file-based skills ride along natively (else inlined).
    native_file_skills = True

    def unavailable(self, option: str) -> RangerError:
        return RangerError(
            f"{self.name!r} harness does not support {option!r} — "
            "remove it for this backend (see docs/API.md, Backends)"
        )

    def build_cmd(self, o: dict, full_prompt: str, skill_files: list):
        """Return (cmd_argv, final_prompt).

        `o` holds resolved run options (model, cwd, timeout, auto,
        mode, title, effort, stats, backend...).
        `skill_files` are attached markdown files/dirs; either wire them to
        a native flag or inline them into the returned prompt.
        """
        raise NotImplementedError

    def parse_output(self, stdout: str, want_stats: bool):
        """Return unmodified answer text and optional telemetry.

        `info` may carry telemetry fields merged into `agent.last` when
        `want_stats` (model_s, input_tokens, ...). Return None
        when stats were not requested or unavailable.
        """
        raise NotImplementedError

    def list_models(self, match: str | None) -> list[str]:
        raise RangerError(
            f"model enumeration is not available for {self.name!r}: "
            "set the model in its config file or pass model= explicitly"
        )


def _events(stdout: str, backend: str):
    """Allow CLI banners, but never silently discard broken JSON events."""
    for line in stdout.splitlines():
        if not line.lstrip().startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError as exc:
            raise RangerProtocolError(f"{backend} returned malformed JSON") from exc
        kind = event.get("type")
        if kind in ("error", "turn.failed", "session.error"):
            raise RangerHarnessError(f"{backend} reported {kind}")
        yield event


def _object(event, key):
    value = event.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise RangerProtocolError(f"Invalid event field: {key}")
    return value


def _text(part):
    if not isinstance(part.get("text"), str):
        raise RangerProtocolError("Invalid assistant message text")
    return part["text"]


def _sum_usage(parts, key):
    values = [part.get(key) for part in parts]
    if not values:
        return None
    if key == "cost":
        if all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in values):
            return math.fsum(values)
    elif all(type(v) is int and v >= 0 for v in values):
        return sum(values)
    return None


class _OpenCodeBackend(_Backend):
    name = "opencode"
    executable = name
    reports_cost = True
    cli_efforts = ("high",)
    install_hint = "install it from https://opencode.ai"

    def build_cmd(self, o, full_prompt, skill_files):
        # --standalone: a private server inside our process tree, so a timeout
        # or Ctrl+C really stops the agent (the background service would not)
        cmd = ["opencode", "run", "--standalone", "--model", o["model"]]
        if o["mode"]:
            cmd += ["--agent", o["mode"]]
        if o["auto"]:
            cmd.append("--auto")
        if o["title"]:
            cmd += ["--title", o["title"]]
        if o["effort"] == "high":
            cmd.append("--thinking")
        if o["stats"]:
            cmd += ["--format", "json"]
        for f in skill_files:
            cmd += ["--file", str(f)]
        cmd.append("--")      # nothing after this can be parsed as a flag —
        cmd.append(full_prompt)  # the prompt is data, never options
        return cmd, full_prompt

    def parse_output(self, stdout, want_stats):
        if not want_stats:
            return stdout, None
        parts_text, starts, ends = [], [], []
        finishes = []
        tools = set()
        for obj in _events(stdout, self.name):
            part = _object(obj, "part")
            if part.get("type") == "step-finish":
                finishes.append(part)
            if part.get("type") == "tool" and isinstance(part.get("callID"), str):
                tools.add(part["callID"])
            if part.get("type") == "text":
                parts_text.append(_text(part))
                t = _object(part, "time")
                for key, times in (("start", starts), ("end", ends)):
                    if isinstance(t.get(key), (int, float)):
                        times.append(t[key])
        if not parts_text:
            raise RangerProtocolError("opencode returned no text events")
        answer = "\n".join(parts_text)
        model_ms = (max(ends) - min(starts)) / 1000 if starts and ends else None
        info = {
            "model_s": round(model_ms, 2) if model_ms is not None else None,
            "parts": len(parts_text),
            "chars": len(answer),
        }
        tokens = [_object(step, "tokens") for step in finishes]
        caches = [_object(t, "cache") for t in tokens]
        reads = _sum_usage(caches, "read")
        writes = _sum_usage(caches, "write")
        incoming = _sum_usage(tokens, "input")
        # Normalize input to include cache reads and writes for both adapters.
        total_input = None if None in (incoming, reads, writes) else incoming + reads + writes
        info.update(input_tokens=total_input, cached_input_tokens=reads,
                    output_tokens=_sum_usage(tokens, "output"),
                    reasoning_tokens=_sum_usage(tokens, "reasoning"),
                    cost_usd=_sum_usage(finishes, "cost"),
                    tool_calls=len(tools) if tools else None)
        return answer, info

    def list_models(self, match):
        from . import _run_contained

        try:
            proc = _run_contained(
                ["opencode", "models"],
                capture_output=True, text=True, timeout=60,
                encoding="utf-8", errors="replace",
                start_new_session=True,
            )
        except FileNotFoundError:
            raise RangerHarnessError(
                f"opencode CLI not found on PATH — {self.install_hint}"
            ) from None
        except subprocess.TimeoutExpired:
            raise RangerTimeout("opencode models timed out after 60s") from None
        except OSError as exc:
            raise RangerHarnessError(
                f"opencode models could not be run: {exc}"
            ) from None
        if proc.returncode != 0:
            raise RangerHarnessError(
                f"opencode models failed:\n{proc.stderr.strip()}"
            )
        ids = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if match:
            needle = match.lower()
            ids = [i for i in ids if needle in i.lower()]
        return ids


class _CodexBackend(_Backend):
    name = "codex"
    executable = name
    reports_cost = False
    cli_efforts = ("low", "high")
    install_hint = "install it from https://github.com/openai/codex"
    native_file_skills = False  # markdown skills are inlined into prompts

    def build_cmd(self, o, full_prompt, skill_files):
        for k in ("mode", "title"):
            if o.get(k):
                raise self.unavailable(k)
        if skill_files:
            blocks = []
            for f in skill_files:
                blocks.append(
                    f"### Attached skill file: {f}\n"
                    + Path(f).read_text(encoding="utf-8")
                )
            full_prompt = (
                "## Attached operating instructions (skill files)\n\n"
                + "\n\n".join(blocks)
                + "\n\n## Task\n"
                + full_prompt
            )
        cmd = ["codex", "exec", "--skip-git-repo-check"]
        if o["cwd"]:
            cmd += ["-C", o["cwd"]]
        # agent autonomy: --approve-for-me routes approvals through
        # automatic review with its own workspace-write sandbox (it
        # conflicts with -s); auto=False pins a read-only sandbox
        # (exec cannot be interactive)
        if o["auto"]:
            cmd.append("--approve-for-me")
        else:
            cmd += ["-s", "read-only"]
        if o["model"]:
            cmd += ["-m", o["model"]]
        # Map ranger's effort scale onto Codex's reasoning setting.
        if o["effort"] == "low":
            cmd += ["-c", 'model_reasoning_effort="low"']
        elif o["effort"] == "high":
            cmd += ["-c", 'model_reasoning_effort="high"']
        cmd.append("--json")
        cmd.append("--")        # prompt is data, never options
        cmd.append(full_prompt)
        return cmd, full_prompt

    def parse_output(self, stdout, want_stats):
        texts, usages = [], []
        tool_calls = 0
        completed = False
        for obj in _events(stdout, self.name):
            kind = obj.get("type")
            if kind == "item.completed":
                item = _object(obj, "item")
                if item.get("type") == "agent_message":
                    texts.append(_text(item))
                elif item.get("type") in ("command_execution", "mcp_tool_call", "web_search"):
                    tool_calls += 1
            elif kind == "turn.completed":
                completed = True
                usages.append(_object(obj, "usage"))
        if not completed or not texts:
            raise RangerProtocolError("codex returned an incomplete turn or no agent message")
        answer = "\n".join(texts)
        if not want_stats:
            return answer, None
        info = {
            "model_s": None,  # codex reports token usage, not model seconds
            "parts": len(texts),
            "chars": len(answer),
        }
        info["tool_calls"] = tool_calls if tool_calls else None
        for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_tokens"):
            info[key] = _sum_usage(usages, key)
        return answer, info


register_backend("opencode", _OpenCodeBackend)
register_backend("codex", _CodexBackend)


class ScriptedBackend:
    """Consume one canned reply or prompt callback per call, entirely in process."""

    def __init__(self, responses: Iterable[str | Callable[[str], str]]):
        if isinstance(responses, (str, bytes)):
            raise TypeError("Pass an iterable of responses, not a single string")
        self._responses = deque(responses)
        self.prompts: list[str] = []

    def _next(self, prompt):
        if not self._responses:
            raise RangerHarnessError("ScriptedBackend has no remaining responses")
        self.prompts.append(prompt)
        return self._responses.popleft()

    async def respond_async(self, prompt: str) -> str:
        """Allow async scripted callbacks for cooperative runtime fixtures."""
        import asyncio
        import inspect
        response = self._next(prompt)
        if inspect.iscoroutinefunction(response):
            answer = await response(prompt)
        elif callable(response):
            answer = await asyncio.to_thread(response, prompt)
        else:
            answer = response
        return self._validate(answer)

    def respond(self, prompt: str) -> str:
        response = self._next(prompt)
        return self._validate(response(prompt) if callable(response) else response)

    @staticmethod
    def _validate(answer):
        if not isinstance(answer, str):
            raise RangerProtocolError("ScriptedBackend responses must be strings")
        return answer
