"""Ranger agent configuration, commands, context, and execution."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Callable

from .adapters import _BACKEND_CLASSES, ScriptedBackend, _CodexBackend, _OpenCodeBackend
from ._live import active
from .config import _RUN_KEYS, _resolve_model, _validate_timeout, _validate_run_configuration
from .harness import _run_loop
from .parsing import parse_verdict
from .process import _run_exception, run_gate
from .results import Result, RangerError, RangerHarnessError, RangerProtocolError, _GateResult
from .terminal import _clip, _finish_run


logger = logging.getLogger("ranger")


def _looks_like_skill_path(entry: str) -> bool:
    """Distinguish explicit-looking file paths from prose operating grants."""
    return (entry.endswith(".md") or "/" in entry or "\\" in entry
            or entry.startswith((".", "~")))


# Commands whose answers must be pure facts about the world, never colored
# by conversation history (paradigm law: context memory colors dialogues,
# never facts). Recall is skipped for these; recording still happens.
_PURE_LABELS = frozenset({"check", "choose", "items", "search", "summarize"})

# How many characters of recorded context a run may recall, max.
_MEMORY_BUDGET = 20000


_ENV_UNSET = object()


def _history_limit(value):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError("history_limit must be a non-negative integer or None")
    return value


class Ranger:
    """A coding agent backed by a CLI or a scripted worker.

    By default a model call spawns a headless `opencode run` in the working
    directory and returns the agent's final answer as a string.

    Args:
        model: opencode model ID in "provider/model" form; defaults to
            the RANGER_MODEL environment variable, then the package
            default (see `Ranger.models()`).
        cwd: working directory for the agent (defaults to os.getcwd()).
        timeout: seconds to wait for each run (default 10 min).
        auto: auto-approve tool permissions so the agent can actually
            read/write files without an interactive prompt.
        title: optional run title for opencode runs.
        pretty: live terminal progress (spinner, colors, clocks) on stderr
            while each command runs; off automatically when stderr is not a
            TTY or NO_COLOR is set.
        memory: record every command exchange to `self.context` (OpenAI
            message format) and recall recent context in later runs within
            a character budget. Manage with `context_summarize()` /
            `context_compact()` / `context_clear()`.
        skills: allow-list of skills/tools the agent may use for each
            run. Entries may be a path to a markdown/SKILL.md file
            (attached via opencode's --file flag), a directory (its
            SKILL.md and *.md files are attached), or a plain prose
            grant that is injected into the prompt as guidance.
        mode: opencode agent name to run as ("build", "plan", "general",
            or any custom agent defined in the project's opencode config).
        effort: "low" | "medium" | "high" depth directive. "low" biases
            the prompt toward brevity; "high" requests deep reasoning and a
            verify-before-answering directive; "medium" is neutral.
        stats: request runs in JSON mode and record telemetry into
            `agent.last` (wall/model time, part count, answer size).
        history_limit: maximum retained conversation pairs after a recorded call.
        backend: CLI name ("opencode" by default) or a ScriptedBackend instance.
            The public API is identical; harness differences (CLI flags,
            stats schemas) are absorbed internally. See the
            Backends section of docs/API.md for the exact behavior map.

    Every command method also accepts any of these as a keyword override for
    that single call, e.g. `agent.do(goal, model=..., timeout=...)`.
    """

    def __init__(
        self,
        model: str | None = None,
        cwd: str | Path | None = None,
        timeout: float = 600.0,
        retries: int = 0,
        env: dict[str, str] | None = None,
        auto: bool = True,
        title: str | None = None,
        pretty: bool = True,
        memory: bool = True,
        memory_budget: int = _MEMORY_BUDGET,
        skills: list | None = None,
        mode: str | None = None,
        effort: str = "medium",
        stats: bool = False,
        backend: str | ScriptedBackend = "opencode",
        history_limit: int | None = None,
    ) -> None:
        if effort not in ("low", "medium", "high"):
            raise ValueError(f"effort must be low|medium|high, got {effort!r}")
        if not isinstance(backend, ScriptedBackend) and backend not in _BACKEND_CLASSES:
            raise ValueError(
                f"backend must be one of {', '.join(sorted(_BACKEND_CLASSES))}, "
                f"got {backend!r}"
            )
        _validate_run_configuration(timeout, retries, memory_budget)
        self.history_limit = _history_limit(history_limit)
        self.backend = backend
        self._model_explicit = model
        self.cwd = str(Path(cwd).resolve()) if cwd else None
        self.timeout = timeout
        self.retries = retries
        self.env = env
        self.auto = auto
        self.mode = mode
        self.title = title
        self.pretty = pretty
        self.memory = memory
        self.memory_budget = memory_budget
        self.skills = skills
        self.effort = effort
        self.stats = stats
        self.last: dict = {}
        #: OpenAI-format conversation state: {"role", "content"} dicts.
        self.context: list[dict] = []

    @property
    def model(self) -> str | None:
        """The effective default model for this agent's current backend."""
        return _resolve_model(self._model_explicit, self.backend)

    @model.setter
    def model(self, value: str | None) -> None:
        self._model_explicit = value

    def __repr__(self) -> str:
        return (
            f"Ranger(model={self.model!r}, backend={self.backend!r}, "
            f"memory={self.memory!r}, cwd={self.cwd!r})"
        )

    # ------------------------------------------------------------------ #
    # discovery & configuration

    @staticmethod
    def models(match: str | None = None, backend: str = "opencode") -> list[str]:
        """List available model IDs for a harness.

        Delegates to the backend adapter: opencode runs `opencode models`;
        backends whose CLI cannot enumerate models raise RangerError with
        guidance (codex models are set in ~/.codex/config.toml or passed
        as model=).

        Args:
            match: optional substring filter (case-insensitive).
            backend: backend name (default "opencode").
        """
        try:
            adapter = _BACKEND_CLASSES[backend]()
        except KeyError:
            raise ValueError(
                f"unknown backend {backend!r} (registered: "
                f"{', '.join(sorted(_BACKEND_CLASSES))})"
            ) from None
        return adapter.list_models(match)

    def with_config(self, **overrides) -> "Ranger":
        """Return a copy of this Ranger with run settings overridden.

        Useful for keeping configured variants side by side:

            smart = Ranger(model="openrouter/anthropic/claude-sonnet-4.5")
            builder = smart.with_config(mode="build", auto=True)
        """
        for key in overrides:
            if key not in _RUN_KEYS and key not in ("cwd", "history_limit"):
                raise TypeError(f"unknown config key: {key!r} (valid: {', '.join(_RUN_KEYS + ('cwd', 'history_limit'))})")
        clone = Ranger.__new__(Ranger)
        clone.__dict__ = dict(self.__dict__)
        # mutable state must not leak between configured copies
        clone.context = [dict(m) for m in self.context]
        clone.last = dict(self.last)
        for key, value in overrides.items():
            if key == "cwd" and value is not None:
                value = str(Path(value).resolve())
            setattr(clone, key, value)
        clone.history_limit = _history_limit(clone.history_limit)
        if clone.env is not None:
            clone.env = dict(clone.env)
        if isinstance(clone.skills, list):
            clone.skills = clone.skills.copy()
        return clone

    # ------------------------------------------------------------------ #
    # context management

    def context_summarize(self) -> str:
        """Ask the agent for a text digest of the recorded context.

        History is left untouched (the transcript-bearing request is never
        recorded back, so repeated summarization cannot nest). Returns ""
        when nothing is recorded.
        """
        if not self.context:
            return ""
        transcript = "\n\n".join(f"[{m['role']}] {m['content']}" for m in self.context)
        digest = self._run(
            "Summarize the following context history into a compact digest: "
            "commands issued, what was learned/decided, files touched, facts "
            "worth keeping. Plain text, bullet points.\n\n"
            + transcript,
            label="summarize",
            memory=False,  # the transcript is embedded explicitly — recording
        )                  # it back would nest history into history
        return digest

    def context_compact(self) -> str:
        """Collapse the whole history into one system summary message.

        The digest replaces self.context, so future runs recall a bounded
        summary instead of the full transcript. Returns the digest.
        """
        digest = self.context_summarize()
        if self.context and not digest.strip():
            raise RangerProtocolError("Empty summary; original context preserved")
        if digest:
            self.context = [{"role": "system", "content": digest}]
        return digest

    def context_clear(self) -> list[dict]:
        """Wipe the recorded context; returns what was cleared."""
        old, self.context = self.context, []
        return old

    # ------------------------------------------------------------------ #
    # commands

    def goal(self, instruction: str, **ov) -> str:
        """Work on an instruction and return the agent's report."""
        return self._run(instruction, label="goal", **ov)

    def loop(self, instruction: str, gate: str, max_iter: int = 3, **ov) -> Result:
        """Work toward an instruction until a shell command succeeds or the budget runs out.

        The gate runs before any agent work and after each attempt. Its output
        is included in the next attempt so the agent can address failures.
        """
        if not isinstance(max_iter, int) or isinstance(max_iter, bool) or max_iter < 0:
            raise ValueError("max_iter must be a non-negative integer")
        if not isinstance(gate, str) or not gate.strip():
            raise ValueError("gate must be a non-empty shell command")
        self._run_options(ov)
        gate_options = {"timeout": ov.get("timeout")}
        if "env" in ov:
            gate_options["env"] = ov["env"]
        return _run_loop(self, instruction, gate, max_iter, gate_options, ov)

    def ask(self, prompt: str, **ov) -> str:
        """Send an arbitrary prompt to the agent and return its answer."""
        return self._run(prompt, label="ask", **ov)

    def summarize(self, file: str | Path, **ov) -> str:
        """Read a file and return a concise text summary of its contents.

        Relative paths resolve against the agent's cwd, not the Python
        process's.
        """
        path = Path(file)
        if not path.is_absolute():
            path = Path(self.cwd or Path.cwd()) / path
        prompt = (
            f"Read the file at {path.resolve()}. "
            "Then reply with a concise summary of what it contains. "
            "Reply with the summary text only, no preamble."
        )
        return self._run(prompt, label="summarize", **ov)

    def write(self, task: str, path: str | Path | None = None, *,
              validate: Callable[[Path], bool] | None = None, **ov) -> str:
        """Have the agent produce a written document/answer as a file.

        Returns the path of the file that was written.
        """
        if path is None:
            slug = re.sub(r"[^a-z0-9_-]+", "_", task.strip().lower())[:40]
            slug = slug.strip("_-") or "ranger_out"
            out = Path(self.cwd or Path.cwd()) / (
                f"ranger_{slug}_{int(time.time())}_{uuid.uuid4().hex[:6]}.md"
            )
        else:
            out = Path(path)
            if not out.is_absolute():
                out = Path(self.cwd or Path.cwd()) / out
        if validate is not None and not callable(validate):
            raise TypeError("validate must be a callable")
        if out.is_symlink() or (out.exists() and not out.is_file()):
            raise RangerError(f"agent did not write the expected file; invalid destination: {out}")
        # A fresh sibling prevents previous output from satisfying this request.
        staged = out.exists() or validate is not None
        target = out.with_name(f".ranger-{uuid.uuid4().hex}{out.suffix}") if staged else out
        prompt = (
            f"{task}\n\n"
            f"Write your complete answer as a file at exactly: {target.resolve()}\n"
            "Do not print the answer to stdout; the file IS the answer. "
            "When done, reply with the file path only."
        )
        try:
            self._run(prompt, label="write", **ov)
            if target.is_symlink() or not target.is_file():
                raise RangerError(f"agent did not write the expected file: {out}")
            if validate is not None and validate(target) is not True:
                raise RangerError(f"Output failed validation: {out}")
            if staged:
                target.replace(out)
        finally:
            if staged and (target.is_file() or target.is_symlink()):
                target.unlink(missing_ok=True)
        return str(out)

    def do(self, goal: str, **ov) -> str:
        """Execute a goal against the filesystem like a CLI agent run.

        The agent may create, edit and delete files and run shell commands
        in the working directory. Returns its final report.
        """
        prompt = (
            f"Accomplish this goal in the current directory: {goal}\n"
            "Use your file and shell tools to actually do the work. "
            "When finished, reply with a short report: what you did, "
            "which files changed, and anything that failed."
        )
        return self._run(prompt, label="do", **ov)

    def search(self, goal: str, **ov) -> str:
        """Search the working directory and report where/what matches.

        Returns a multiline report: file paths, line numbers and snippets.
        """
        prompt = (
            f"Search this codebase to answer: {goal}\n"
            "Use grep/glob tools over the working directory. "
            "Reply with a plain multiline report: each match as "
            "`file:line` followed by the matching line or a short note. "
            "No code changes."
        )
        return self._run(prompt, label="search", **ov)

    def check(self, condition: str, *, strict: bool = True, **ov) -> bool:
        """Verify a claim about repo state; return True or False.

        The agent may run whatever it needs (commands, file reads) to
        establish the truth, but its answer contract is strict: the first
        line must be YES or NO. Set strict=False for legacy replies. Errors raise
        RangerError rather than guessing.

            agent.check("all tests pass")        # -> bool
            agent.check("README mentions the license")
        """
        if type(strict) is not bool:
            raise TypeError("strict must be a bool")
        prompt = (
            f"Decide whether this condition is TRUE in the current directory: "
            f"{condition}\n"
            "Actually verify it with file reads or shell commands — never "
            "guess. The verdict must be the very first thing you print: "
            "a line containing only YES or only NO, nothing before it. "
            "One short line of evidence may follow it. No other preamble."
        )
        answer = self._run(prompt, label="check", **ov)
        return parse_verdict(answer, strict)

    def choose(self, question: str, options: list[str], **ov) -> str:
        """Answer a question by selecting exactly one supplied option.

        Surrounding whitespace, quotes, backticks, and one trailing period are
        ignored before the reply is matched case-insensitively. Anything else
        is an error rather than a best-effort choice.
        """
        if not options:
            raise ValueError("choose() requires at least one option")
        if not all(isinstance(option, str) for option in options):
            raise TypeError("choose() options must be strings")
        if any(not option for option in options):
            raise ValueError("choose() options must not be empty")
        normalized = [option.casefold() for option in options]
        if len(set(normalized)) != len(normalized):
            raise ValueError("choose() options must be unique ignoring case")
        prompt = (
            f"Answer this question by choosing exactly one option: {question}\n"
            "Reply with the chosen option text only, exactly as written, with "
            "no explanation or punctuation. Your options are:\n"
            + "\n".join(f"- {option}" for option in options)
        )
        answer = self._run(prompt, label="choose", **ov)
        for option in options:
            if answer.casefold() == option.casefold():
                return option
        answer = answer.strip("'\"`").removesuffix(".").strip("'\"`")
        for option in options:
            if answer.casefold() == option.casefold():
                return option
        raise RangerError(
            f"choose() reply did not match an option from:\n{answer[:300]}"
        )

    def items(self, question: str, **ov) -> list[str]:
        """Return short items for a question, parsed from ``- `` reply lines."""
        prompt = (
            f"List the short items that answer this question: {question}\n"
            "Reply with one item per line, each prefixed with '- '. "
            "Do not include any other text. Reply with no lines if there are no items."
        )
        answer = self._run(prompt, label="items", **ov)
        return [line[2:].strip() for line in answer.splitlines()
                if line.startswith("- ") and line[2:].strip()]

    def gate(self, command: str, timeout: float | None = None, *,
             env: dict[str, str] | None | object = _ENV_UNSET) -> _GateResult:
        """Run a shell command and return its mechanically verified result.

        No model involved — pure subprocess. Use for checkable success
        conditions in your loops. The command runs in its own process
        group: a timeout (with ``code=None``) or an interrupt (re-raises)
        kills the whole group — no orphaned pipeline keeps running.

            if agent.gate("python -m pytest -q"):
                ...
        """
        effective_timeout = self.timeout if timeout is None else timeout
        _validate_timeout(effective_timeout)
        effective_env = self.env if env is _ENV_UNSET else env
        child_env = None
        if effective_env or self.cwd:
            child_env = dict(os.environ)
            if effective_env:
                child_env.update(effective_env)
            if self.cwd:
                child_env["PWD"] = self.cwd
        return run_gate(command, self.cwd, child_env, effective_timeout)

    # ------------------------------------------------------------------ #
    # multi-agent review
    #
    # Review is an ordinary typed call between two agents. Cross-agent
    # material travels as explicitly-labeled unverified claims, and the
    # reviewer runs free of its own chat history (law 4: memory colors
    # dialogues, never facts about someone else's work).

    @staticmethod
    def _last_claim(other: "Ranger") -> str:
        """The other agent's most recent substantive assertion."""
        for msg in reversed(getattr(other, "context", [])):
            if msg.get("role") == "assistant" and msg.get("content", "").strip():
                return msg["content"]
        raise RangerError(
            "that agent has no recorded claim yet — pass one explicitly "
            "(claim=/author=) or let it speak first"
        )

    @staticmethod
    def _decision(text: str, key: str, tokens: tuple) -> str:
        """Parse a strict decision line — never guess (law 2).

        Exactly one `<KEY>: <TOKEN>` line is required; the token must be
        one of `tokens` verbatim (single word, case-insensitive). Zero,
        multiple, or invalid decisions raise RangerError.
        """
        found = re.findall(rf"^[ \t]*{key}[ \t]*:[ \t]*(.*?)[ \t]*$",
                           text, re.IGNORECASE | re.MULTILINE)
        if not found:
            raise RangerError(
                f"could not parse a {key} line from:\n{text[:300]}"
            )
        if len(found) > 1:
            raise RangerError(
                f"{len(found)} conflicting {key} lines — ambiguous reply:\n"
                f"{text[:300]}"
            )
        token = found[0].upper()
        if token not in tokens:
            raise RangerError(
                f"invalid {key} {found[0]!r} — expected one of "
                f"{'/'.join(tokens)}:\n{text[:300]}"
            )
        return token

    @staticmethod
    def _sections(text: str, keys: tuple) -> dict:
        """Extract keyed sections as full multiline blocks (law 5).

        `<KEY>:` opens a section that extends until the next keyed line
        or end of reply. Returns {KEY: text}; missing keys are absent.
        """
        out: dict[str, str] = {}
        current, buf = None, []
        for line in text.splitlines():
            mm = re.match(rf"^\s*({'|'.join(keys)})\s*:(.*)$", line,
                          re.IGNORECASE)
            if mm:
                if current is not None:
                    out[current] = "\n".join(buf).strip()
                current = mm.group(1).upper()
                buf = [mm.group(2)]
            elif current is not None:
                buf.append(line)
        if current is not None:
            out[current] = "\n".join(buf).strip()
        return out


    def review(self, subject: str, author: "Ranger | str | None" = None,
               **ov) -> Result:
        """Review work as a second agent; judge from verified facts.

        `self` is the REVIEWER. The `subject` describes what to review (a
        goal, a file, a change) in the agent's cwd. If `author` is another
        Ranger, its latest report is injected as **claims to verify** —
        never as truth; a bare string is treated as the claims text. The
        review runs without recalled memory, so the verdict is about the
        work, not about anyone's chat history.

        Frozen reply contract the reviewer must honor:

            VERDICT: APPROVE | REJECT | REQUEST_CHANGES
            FINDINGS: <what was actually verified, and how>
            CHANGES:  <exactly what must change; "none" when approving>

        Returns {"passed": bool, "verdict": str, "findings": str,
        "changes": str}. Unparseable replies raise RangerError — review
        never guesses: exactly ONE VERDICT line with a valid token, and
        all three sections present and non-empty (sections may run over
        multiple lines).

            critic.review("the parser handles empty input", author=builder)
        """
        claims = None
        if isinstance(author, Ranger):
            claims = self._last_claim(author)
        elif isinstance(author, str):
            claims = author
        elif author is not None:
            raise TypeError("author must be a Ranger, a claims string, or None")
        ov.pop("memory", None)  # reviews are never colored by chat history
        prompt = "## Review request\n"
        prompt += f"Review this subject in the current directory: {subject}\n"
        if claims:
            prompt += (
                "\n## The author claims (NOT verified — verify everything "
                "yourself against the actual files/commands; trust nothing)\n"
                + claims + "\n"
            )
        prompt += (
            "\nFirst verify the facts directly (read files, run read-only "
            "commands). Then reply in EXACTLY this format and nothing else:\n"
            "VERDICT: APPROVE or VERDICT: REJECT or VERDICT: REQUEST_CHANGES\n"
            "FINDINGS: what you verified and observed, bullet lines\n"
            "CHANGES: exactly what must change, or the single word none\n"
        )
        answer = self._run(prompt, label="review", memory=False, **ov)
        verdict = self._decision(answer, "VERDICT",
                                 ("APPROVE", "REJECT", "REQUEST_CHANGES"))
        secs = self._sections(answer, ("VERDICT", "FINDINGS", "CHANGES"))
        for key in ("FINDINGS", "CHANGES"):
            if not secs.get(key):
                raise RangerError(
                    f"review() reply is missing a non-empty {key} section:\n"
                    f"{answer[:300]}"
                )
        return Result(
            passed=verdict == "APPROVE",
            verdict=verdict,
            findings=secs["FINDINGS"],
            changes=secs["CHANGES"],
        )

    # ------------------------------------------------------------------ #
    # plumbing

    def _resolve_skills(self, granted: object) -> tuple[list[str], list[Path]]:
        """Split prose operating grants from skill files for an adapter."""
        prose_grants: list[str] = []
        skill_files: list[Path] = []
        if isinstance(granted, (str, Path)):
            granted = [granted]
        for entry in granted or []:
            if not isinstance(entry, (str, Path)):
                raise TypeError(
                    "skills entries must be prose strings or pathlib.Path values; "
                    f"got {entry!r}. Pass a skill file/directory path or prose grant."
                )
            path = Path(entry)
            if not path.is_absolute():
                path = Path(self.cwd or str(Path.cwd())) / path
            if path.is_dir():
                files = sorted(path.glob("*.md"))
                if not files:
                    raise RangerError(
                        f"skill directory has no markdown: {path}. Add a .md skill file, "
                        "choose a directory containing one, or pass a prose operating grant instead."
                    )
                skill_files.extend(files)
            elif path.is_file():
                skill_files.append(path)
            elif isinstance(entry, Path) or _looks_like_skill_path(entry):
                raise RangerError(
                    f"skill path does not exist: {path}. Create the file or directory, "
                    "correct the path, or pass a prose operating grant instead."
                )
            else:
                prose_grants.append(entry)
        return prose_grants, skill_files

    def _build_prompt(self, prompt: str, label: str, memory: bool,
                      memory_budget: int, prose_grants: list[str],
                      effort: str) -> str:
        """Add bounded context and run guidance to a request."""
        full_prompt = prompt
        if memory and self.context and label not in _PURE_LABELS:
            selected, total = [], 0
            for msg in reversed(self.context):
                total += len(msg["content"]) + 16
                if total > memory_budget:
                    break
                selected.append(msg)
            if selected:
                transcript = "\n\n".join(
                    f"[{msg['role']}] {msg['content']}"
                    for msg in reversed(selected)
                )
                full_prompt = (
                    "## Previous interaction in context\n"
                    + transcript + "\n\n## Current request\n" + full_prompt
                )
        if prose_grants:
            full_prompt = (
                "## Allowed skills / operating grants for this task\n"
                + "\n".join(f"- {grant}" for grant in prose_grants)
                + "\n\n" + full_prompt
            )
        if effort == "low":
            return full_prompt + "\n\n(Effort directive: low — be brief, minimal ceremony.)"
        if effort == "high":
            return full_prompt + (
                "\n\n(Effort directive: high — work carefully and verify "
                "your answer before replying.)"
            )
        return full_prompt

    def _run_options(self, ov: dict) -> dict:
        unknown = set(ov) - set(_RUN_KEYS)
        if unknown:
            raise TypeError(f"unknown run option(s): {', '.join(sorted(unknown))}")
        opts = {key: getattr(self, key) for key in _RUN_KEYS if key != "model"}
        opts.update(ov)
        _validate_run_configuration(
            opts["timeout"], opts["retries"], opts["memory_budget"]
        )
        backend_name = opts["backend"]
        if not isinstance(backend_name, ScriptedBackend) and backend_name not in _BACKEND_CLASSES:
            raise TypeError(
                f"unknown backend {backend_name!r} (registered: "
                f"{', '.join(sorted(_BACKEND_CLASSES))})"
            )
        effort = (opts["effort"] or "medium").lower()
        if effort not in ("low", "medium", "high"):
            raise TypeError(f"effort must be low|medium|high, got {effort!r}")
        opts["model"] = _resolve_model(ov.get("model", self._model_explicit), backend_name)
        return opts

    def _prepare_run(self, prompt: str, label: str, ov: dict):
        opts = self._run_options(ov)
        backend_name = opts["backend"]
        adapter = (backend_name if isinstance(backend_name, ScriptedBackend)
                   else _BACKEND_CLASSES[backend_name]())

        o = dict(opts)
        o["cwd"] = self.cwd
        effort = (o["effort"] or "medium").lower()
        o["effort"] = effort
        prose_grants, skill_files = self._resolve_skills(o["skills"])
        full_prompt = self._build_prompt(
            prompt, label, opts["memory"], o["memory_budget"], prose_grants, effort
        )
        if isinstance(adapter, ScriptedBackend):
            if skill_files:
                raise RangerError("ScriptedBackend does not support attached files")
            return adapter, o, full_prompt, None, opts["stats"], opts["memory"]
        cmd, _ = adapter.build_cmd(o, full_prompt, skill_files)
        child_env = None
        if o["env"] or self.cwd:
            child_env = dict(os.environ)
            if o["env"]:
                child_env.update(o["env"])
            if self.cwd:
                child_env["PWD"] = self.cwd
        return adapter, o, cmd, child_env, opts["stats"], opts["memory"]

    def _run(self, prompt: str, label: str = "run", **ov) -> str:
        self.last = {}
        adapter, o, cmd, child_env, use_stats, use_memory = self._prepare_run(
            prompt, label, ov
        )
        spinner = None
        started = time.time()
        if o["pretty"] and active.get() is None and getattr(sys.stderr, "isatty", lambda: False)():
            from . import _Spinner
            spinner = _Spinner(label, prompt)
            spinner.start()

        try:
            if isinstance(adapter, ScriptedBackend):
                answer = adapter.respond(cmd)
                info = {"parts": 1, "model_s": None}
            else:
                answer, info = self._invoke(adapter, cmd, o, child_env, label,
                                            spinner, started, use_stats)
            answer = answer.strip()
            if use_stats and info is not None:
                info["chars"] = len(answer)
                info["prompt_chars"] = len(cmd if isinstance(cmd, str) else cmd[-1])
                self.last = {"label": label, "wall_s": round(time.time() - started, 2), **info}
            _finish_run(spinner, label, started, "✓", "green",
                        _clip(answer.splitlines()[0], 90) if answer else "")
            if use_memory:
                self.context.extend((
                    {"role": "user", "content": prompt},
                    {"role": "assistant", "content": answer},
                ))
                if self.history_limit is not None:
                    del self.context[:max(0, len(self.context) - 2 * self.history_limit)]
            return answer
        except KeyboardInterrupt:
            _finish_run(spinner, label, started, "✗", "red", "interrupted by user")
            raise
        finally:
            if spinner is not None:
                spinner.stop()

    def _invoke(self, adapter, cmd, o, child_env, label, spinner, started, use_stats):
        from . import _run_contained

        panel = active.get()
        stream = {}
        if panel and (type(adapter) is _CodexBackend or (type(adapter) is _OpenCodeBackend and use_stats)):
            stream["on_line"] = panel.feed
        for attempt in range(o["retries"] + 1):
            command_started = time.monotonic()
            logger.debug("command start: model=%r label=%r", o["model"], label)
            try:
                proc = _run_contained(
                    cmd, cwd=self.cwd, env=child_env, capture_output=True,
                    text=True, encoding="utf-8", errors="replace",
                    stdin=subprocess.DEVNULL, start_new_session=True,
                    timeout=o["timeout"], **stream,
                )
            except KeyboardInterrupt:
                raise
            except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
                note, error = _run_exception(
                    exc, o["backend"], adapter.install_hint, self.cwd, o["timeout"]
                )
            else:
                if proc.returncode == 0:
                    break
                note = _clip(proc.stderr, 90) or f"exit {proc.returncode}"
                error = RangerHarnessError(
                    f"{o['backend']} run failed (exit {proc.returncode}):\n"
                    f"{proc.stderr.strip()}"
                )
            finally:
                logger.debug(
                    "command finish: model=%r label=%r duration=%.3fs",
                    o["model"], label, time.monotonic() - command_started,
                )
            _finish_run(spinner, label, started, "✗", "red", note)
            if type(error) is RangerError:
                raise error
            if attempt == o["retries"]:
                raise error
        return adapter.parse_output(proc.stdout, use_stats)
