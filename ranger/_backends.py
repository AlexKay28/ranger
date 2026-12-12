"""Harness backend adapters: opencode, codex, pi, openhands, claude.

One build_cmd/parse_output contract per CLI; the public API is identical across them (law 1).

External flag and schema behavior is frozen from official docs of each CLI (landing commits cite the URLs)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from ._util import (RangerError, RangerTimeout, RangerHarnessError,
                    MODELS_TIMEOUT_S, _clip, UI_NOTE_CLIP)

# ====================================================================== #
# Harness backends (adapters)
#
# A backend translates ranger's normalized run options into ONE CLI
# invocation for some headless agent harness, and parses its output back
# into plain answer text (+ optional telemetry dict). Everything else in
# ranger — prompt contracts, context memory, check/gate/until, effort
# directives, the UI — is harness-agnostic and lives above this layer.
#
# To support a new harness: subclass `_Backend`, implement `build_cmd`
# and `parse_output` (and `list_models` if the CLI can enumerate models),
# then `ranger.register_backend("name", YourBackend)`.
# ====================================================================== #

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


def _pi_thinking_args(effort):
    """pi maps effort levels to --thinking flags (nothing for medium)."""
    if effort == "high":
        return ["--thinking", "high"]
    if effort == "low":
        return ["--thinking", "low"]
    return []


class _Backend:
    """Base class for harness adapters. See the module docstring above."""

    name = "?"
    install_hint = "install the harness CLI and put it on PATH"
    #: True when `session=` continuing is natively expressible.
    supports_sessions = True
    #: True when file-based skills ride along natively (else inlined).
    native_file_skills = True

    def unavailable(self, option: str) -> RangerError:
        return RangerError(
            f"{self.name!r} harness does not support {option!r} — "
            "remove it for this backend (see docs/API.md, Backends)"
        )

    @staticmethod
    def _skill_excerpt(path, text: str, budget) -> str:
        """One inlined skill file, verbatim — or an honest head excerpt.

        With `budget` (skills_budget, chars) smaller than the file, the
        FRONT of the file travels (skills front-load their rules) plus
        a marker saying exactly where the excerpt ends. None (default)
        keeps whole files — the frozen composition is byte-identical.
        """
        if budget is None or len(text) <= budget:
            return text
        return (text[:budget].rstrip()
                + f"\n… [skill excerpt clipped at {budget} chars "
                  f"by skills_budget — read the full file: {path}]")

    def _inline_skills(self, full_prompt: str, skill_files: list,
                       budget=None) -> str:
        """Attach markdown skill files by inlining them into the prompt.

        Shared shape for backends without a native file-attachment
        flag (codex, claude, openhands): one header, the file blocks,
        then the task — the exact frozen composition. `budget` is the
        optional per-file excerpt cap (skills_budget).
        """
        if not skill_files:
            return full_prompt
        blocks = [
            f"### Attached skill file: {f}\n"
            + self._skill_excerpt(f, Path(f).read_text(encoding="utf-8"),
                                 budget)
            for f in skill_files
        ]
        return (
            "## Attached operating instructions (skill files)\n\n"
            + "\n\n".join(blocks)
            + "\n\n## Task\n"
            + full_prompt
        )

    def build_cmd(self, o: dict, full_prompt: str, skill_files: list):
        """Return (cmd_argv, final_prompt).

        `o` holds resolved run options (model, cwd, timeout, auto, session,
        agent, mode, title, thinking, effort, stats, backend...).
        `skill_files` are attached markdown files/dirs; either wire them to
        a native flag or inline them into the returned prompt.
        """
        raise NotImplementedError

    def parse_output(self, stdout: str, want_stats: bool):
        """Return (answer_text, info_dict_or_None).

        `info` may carry telemetry fields merged into `agent.last` when
        `want_stats` (session, model_s, input_tokens, ...). Return None
        when stats were not requested or unavailable.
        """
        raise NotImplementedError

    def list_models(self, match: str | None) -> list[str]:
        raise RangerError(
            f"model enumeration is not available for {self.name!r}: "
            "set the model in its config file or pass model= explicitly"
        )

    def _models_via_cli(self, argv: list, call: str,
                        match: "str | None") -> "list[str]":
        """Run one model-listing CLI call; return its filtered id lines.

        The shared list_models seam (law 5): the opencode and pi
        adapters ride this ONE subprocess call with their own argv —
        the missing-CLI, timeout and failed-call error shapes and the
        case-insensitive match filter are one implementation, so the
        two backends' twins cannot drift.
        """
        try:
            proc = subprocess.run(
                argv,
                capture_output=True, text=True,
                timeout=MODELS_TIMEOUT_S,
                encoding="utf-8", errors="replace",
            )
        except FileNotFoundError:
            raise RangerHarnessError(
                f"{self.name} CLI not found on PATH — {self.install_hint}"
            ) from None
        except subprocess.TimeoutExpired:
            raise RangerTimeout(
                f"{call} timed out after {MODELS_TIMEOUT_S}s") from None
        if proc.returncode != 0:
            raise RangerHarnessError(f"{call} failed:\n{proc.stderr.strip()}")
        ids = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        if match:
            needle = match.lower()
            ids = [i for i in ids if needle in i.lower()]
        return ids

    def check_output_schema(self, stdout: str, want_stats: bool) -> None:
        """Refuse silent schema drift (issue #32); no-op by default.

        Called by the transports after a successful (exit 0) run, so a
        structured-output adapter can raise when its parser recognized
        NOTHING — without this guard, a harness event-format change
        would silently turn every answer into "". Text-passthrough
        adapters (stdout IS the answer) never raise here: their output
        cannot be "unrecognized".
        """
        return None


class _OpenCodeBackend(_Backend):
    """opencode CLI adapter: `opencode run`, JSONL parts when stats."""
    name = "opencode"
    install_hint = "install it from https://opencode.ai"

    def _agent_argv(self, o):
        """The --agent argv slice: the named agent, or the plan default.

        dry_run maps to opencode's read-only plan agent (law 4: a
        permission mode, never prompt politeness) and refuses a
        caller who also named an agent/mode — the two cannot compose.
        """
        agent_name = o.get("agent") or o.get("mode")
        if not o.get("dry_run"):
            return ["--agent", agent_name] if agent_name else []
        if agent_name:
            raise RangerError(
                "dry_run maps to opencode's read-only plan agent — "
                "clear agent/mode for this call"
            )
        return ["--agent", "plan"]

    def build_cmd(self, o, full_prompt, skill_files):
        """Assemble the `opencode run` argv; dry_run maps to the plan agent.

        opencode REQUIRES a resolved model id on argv (issue #94): a
        None or empty resolution refuses loudly HERE, at the shared
        prep seam, before any argv exists — it must never become a
        bogus `--model None` flag, and never, by silent omission, a
        run on an unchosen model. A non-str value keeps raising the
        TypeError today's spawn seam already raised (argv elements
        must be str — the same refusal, just earlier).
        """
        model = o.get("model")
        if not isinstance(model, str) or not model:
            if model is not None and model != "":
                raise TypeError(
                    f"opencode --model must be a str id, got "
                    f"{type(model).__name__}")
            raise RangerError(
                "opencode backend resolved no model id — pass model=, "
                "set RANGER_MODEL, or switch backend= to one that owns "
                "its own default model"
            )
        cmd = ["opencode", "run", "--model", model]
        cmd += self._agent_argv(o)
        if o["auto"]:
            cmd.append("--auto")
        if o["session"]:
            cmd += ["--session", o["session"]]
        if o["title"]:
            cmd += ["--title", o["title"]]
        if o["thinking"]:
            cmd.append("--thinking")
        if o["stats"]:
            cmd += ["--format", "json"]
        for f in skill_files:
            cmd += ["--file", str(f)]
        cmd.append("--")      # nothing after this can be parsed as a flag —
        cmd.append(full_prompt)  # the prompt is data, never options
        return cmd, full_prompt

    def parse_output(self, stdout, want_stats):
        """Parse stdout: plain answer text, or JSONL parts + timings."""
        if not want_stats:
            return stdout.strip(), None
        parts_text, session, starts, ends = self._scan_jsonl(stdout)
        answer = "\n".join(parts_text).strip()
        model_ms = (max(ends) - min(starts)) / 1000 if starts and ends else None
        info = {
            "model_s": round(model_ms, 2) if model_ms is not None else None,
            "parts": len(parts_text),
            "chars": len(answer),
            "session": session,
        }
        return answer, info

    @staticmethod
    def _parse_json_line(line: str):
        """One parsed JSON object per JSONL line; None for non-JSON."""
        try:
            return json.loads(line)
        except ValueError:
            return None

    @staticmethod
    def _scan_jsonl(stdout):
        """Collect text parts, the session id and part times from JSONL."""
        parts_text, session, starts, ends = [], None, [], []
        for line in stdout.splitlines():
            obj = _OpenCodeBackend._parse_json_line(line)
            if obj is None:
                continue
            session = obj.get("sessionID") or session
            part = obj.get("part") or {}
            if part.get("type") != "text" or "text" not in part:
                continue
            parts_text.append(part["text"])
            t = part.get("time") or {}
            if t.get("start"):
                starts.append(t["start"])
            if t.get("end"):
                ends.append(t["end"])
        return parts_text, session, starts, ends

    def check_output_schema(self, stdout, want_stats):
        """Raise on silent JSONL drift: stats mode expects event parts.

        Only fires in the structured mode (--format json, stats=True)
        when stdout is NON-EMPTY yet the parser recognized neither a
        text part nor a session id — i.e. nothing in the harness's
        output matched the known event shape. A recognized session
        with zero parts stays legal (a model may legitimately answer
        nothing), as does empty stdout (exit 0 with no output).
        """
        if not want_stats or not stdout.strip():
            return None
        parts, session, _starts, _ends = self._scan_jsonl(stdout)
        if not parts and session is None:
            raise RangerHarnessError(
                f"{self.name} returned no parseable output events "
                f"(schema drift?) — raw stdout tail:\n"
                f"{_clip(stdout.strip(), UI_NOTE_CLIP)}"
            )

    def list_models(self, match):
        """Model ids via `opencode models`, optionally filtered by match."""
        return self._models_via_cli(["opencode", "models"],
                                    "opencode models", match)


class _CodexBackend(_Backend):
    """OpenAI codex CLI adapter: exec subcommand with JSONL events."""
    name = "codex"
    install_hint = "install it from https://github.com/openai/codex"
    native_file_skills = False  # markdown skills are inlined into prompts

    def _sandbox_argv(self, o):
        """Per-run sandbox/approval argv: session resume vs fresh exec."""
        if o["session"]:
            # resume shares -m/-c/--json but takes neither -C nor -s
            # flags; requested model and a read-only policy are still
            # honored via -c/-m (auto=True keeps the session's existing
            # policy)
            cmd = ["codex", "exec", "resume", "--skip-git-repo-check",
                   o["session"]]
            # read-only when requested: explicit auto=False, or dry_run
            # (a permission mode — resume shares -c, not -s)
            if not o["auto"] or o.get("dry_run"):
                cmd += ["-c", 'sandbox_mode="read-only"']
            return cmd
        cmd = ["codex", "exec", "--skip-git-repo-check"]
        if o["cwd"]:
            cmd += ["-C", o["cwd"]]
        # agent autonomy: --approve-for-me routes approvals through
        # automatic review with its own workspace-write sandbox (it
        # conflicts with -s); auto=False — or dry_run — pins a
        # read-only sandbox (exec cannot be interactive)
        if o["auto"] and not o.get("dry_run"):
            cmd.append("--approve-for-me")
        else:
            cmd += ["-s", "read-only"]
        return cmd

    def _reasoning_argv(self, o):
        """Effort/thinking map onto codex reasoning config flags."""
        if o["thinking"]:
            return ["-c", 'model_reasoning_effort="high"']
        if o["effort"] == "low":
            return ["-c", 'model_reasoning_effort="low"']
        if o["effort"] == "high":
            return ["-c", 'model_reasoning_effort="high"']
        return []

    def build_cmd(self, o, full_prompt, skill_files):
        for k in ("agent", "mode", "title"):
            if o.get(k):
                raise self.unavailable(k)
        full_prompt = self._inline_skills(full_prompt, skill_files,
                                          o.get("skills_budget"))
        cmd = self._sandbox_argv(o)
        if o["model"]:
            cmd += ["-m", o["model"]]
        cmd += self._reasoning_argv(o)
        cmd += ["--json"]
        cmd.append("--")        # prompt is data, never options
        cmd.append(full_prompt)
        return cmd, full_prompt

    def _json_line(self, line: str):
        """Parse one stream line into a JSON object, or None."""
        line = line.strip()
        if not line.startswith("{"):
            return None
        try:
            return json.loads(line)
        except ValueError:
            return None

    def _jsonl_events(self, stdout):
        """Yield each parsed JSON object from the event stream.

        codex emits a JSONL of typed events; non-JSON noise (banners,
        progress lines) is skipped, never fatal.
        """
        for line in stdout.splitlines():
            obj = self._json_line(line)
            if obj is not None:
                yield obj

    def _collect_item_text(self, item, texts) -> None:
        """Append an item.completed agent message, when there is one."""
        if item.get("type") == "agent_message" and item.get("text"):
            texts.append(item["text"])

    def _apply_event(self, obj, texts, thread, usage) -> tuple:
        """Fold one codex event into the running scan state."""
        kind = obj.get("type")
        if kind == "thread.started":
            thread = obj.get("thread_id") or thread
            return thread, usage
        if kind == "item.completed":
            self._collect_item_text(obj.get("item") or {}, texts)
            return thread, usage
        if kind == "turn.completed":
            usage = obj.get("usage") or usage
        return thread, usage

    def _collect_events(self, stdout):
        """Scan codex's JSONL event stream: texts, thread id, usage."""
        texts, thread, usage = [], None, None
        for obj in self._jsonl_events(stdout):
            thread, usage = self._apply_event(obj, texts, thread, usage)
        return texts, thread, usage

    def parse_output(self, stdout, want_stats):
        """Fold codex JSONL events into the final message and info."""
        texts, thread, usage = self._collect_events(stdout)
        answer = "\n".join(texts).strip()
        if not want_stats:
            return answer, None
        info = {
            "model_s": None,  # codex reports token usage, not model seconds
            "parts": len(texts),
            "chars": len(answer),
            "session": thread,
        }
        if usage:
            info.update({
                "input_tokens": usage.get("input_tokens"),
                "cached_input_tokens": usage.get("cached_input_tokens"),
                "output_tokens": usage.get("output_tokens"),
            })
        return answer, info

    def check_output_schema(self, stdout, want_stats):
        """Raise on silent JSONL drift (issue #32, extended to codex).

        codex ALWAYS runs --json (stats or not), so its stdout is an
        event stream, never the answer itself: non-empty stdout where
        the scan recognized NOTHING — no text, no thread id, no usage,
        anywhere — means the event format drifted and the answer would
        silently be "". This does NOT contradict codex's documented
        "non-JSON noise is never fatal" line: noise AROUND a recognized
        event (a thread id, a usage line, an agent message) stays
        legal, as does empty stdout; only total non-recognition fires.
        """
        if not stdout.strip():
            return None
        texts, thread, usage = self._collect_events(stdout)
        if not texts and thread is None and usage is None:
            raise RangerHarnessError(
                f"{self.name} returned no parseable output events "
                f"(schema drift?) — raw stdout tail:\n"
                f"{_clip(stdout.strip(), UI_NOTE_CLIP)}"
            )


class _PiBackend(_Backend):
    """pi CLI adapter: `--print` output, effort maps to --thinking levels."""
    name = "pi"
    install_hint = "install it from https://pi.dev (curl -fsSL https://pi.dev/install.sh | sh)"
    supports_sessions = True
    native_file_skills = True   # --skill takes files AND directories

    def build_cmd(self, o, full_prompt, skill_files):
        """Assemble the `pi --print` argv; dry_run is refused loudly."""
        cmd = ["pi", "--print"]
        # pi has no permission system at all — dry_run/read-only cannot
        # be mapped to it, so it refuses loudly instead of pretending
        if o.get("dry_run"):
            raise self.unavailable("dry_run")
        if o["model"]:
            cmd += ["--model", o["model"]]
        if o["session"]:
            # opens the exact session id or creates it if absent
            cmd += ["--session-id", o["session"]]
        if o["title"]:
            cmd += ["--name", o["title"]]
        if o["thinking"]:
            cmd += ["--thinking", "high"]
        else:
            cmd += _pi_thinking_args(o["effort"])
        for f in skill_files:
            cmd += ["--skill", str(f)]
        # agent/mode/pi has no concept of either; pi has no permission
        # system at all, so o["auto"] maps to nothing — never emit
        # flags pi does not know (it rejects unknown short options).
        if o.get("agent") or o.get("mode"):
            raise self.unavailable(o.get("agent") or o.get("mode"))
        cmd.append("--")        # prompt is data, never options
        cmd.append(full_prompt)
        return cmd, full_prompt

    def parse_output(self, stdout, want_stats):
        # --print writes the final assistant text to stdout; no
        # structured telemetry without --mode json (deferred).
        return stdout.strip(), None

    def list_models(self, match):
        """Model ids via `pi --list-models`, optionally filtered by match."""
        return self._models_via_cli(["pi", "--list-models"],
                                    "pi --list-models", match)


class _OpenHandsBackend(_Backend):
    """OpenHands CLI adapter: JSON stdout carrying the embedded session id."""
    name = "openhands"
    install_hint = "install the OpenHands CLI from https://docs.openhands.dev"
    supports_sessions = True
    native_file_skills = False  # markdown skills are inlined into prompts

    def build_cmd(self, o, full_prompt, skill_files):
        """Assemble the OpenHands headless argv; model via LLM_MODEL env."""
        # headless has no approval flow and no agent/title/thinking/mode
        # flags; the model is selected via LLM_MODEL env (never as a
        # CLI flag) together with --override-with-envs.
        for k in ("agent", "mode", "title", "thinking"):
            if o.get(k):
                raise self.unavailable(k)
        # headless ALWAYS runs always-approve and that cannot be changed,
        # so a read-only dry run cannot be guaranteed — refuse it loudly
        if o.get("dry_run"):
            raise self.unavailable("dry_run")
        full_prompt = self._inline_skills(full_prompt, skill_files,
                                          o.get("skills_budget"))
        cmd = ["openhands", "--headless"]
        if o["session"]:
            cmd += ["--resume", o["session"]]
        # model= never becomes a CLI flag: headless honors LLM_MODEL
        # only via --override-with-envs, and user settings are never
        # persisted. Fold it into the env overlay (computed after
        # build_cmd, so mutating o here reaches the child process).
        if o.get("model"):
            o["env"] = {**(o.get("env") or {}), "LLM_MODEL": o["model"]}
            cmd.append("--override-with-envs")
        cmd += ["--task", full_prompt]
        return cmd, full_prompt

    def parse_output(self, stdout, want_stats):
        # plain headless prints the agent transcript; the JSONL
        # (--json) event schema is not stable enough to parse yet.
        return stdout.strip(), None


class _ClaudeBackend(_Backend):
    """claude CLI adapter: `--output-format json`, one result object."""
    name = "claude"
    install_hint = "install the Claude Code CLI (https://code.claude.com/docs)"
    supports_sessions = True  # new session ids are READ from json output
    native_file_skills = False  # markdown skills are inlined into prompts

    def build_cmd(self, o, full_prompt, skill_files):
        """Assemble `claude -p` argv; permission modes map from auto/dry_run."""
        # Claude Code headless: `claude -p "<prompt>"` is one
        # non-interactive turn. Agent/mode/title/thinking have no frozen
        # headless flag, and effort has no CLI translation — both raise
        # loudly instead of silently degrading.
        for k in ("agent", "mode", "title", "thinking"):
            if o.get(k):
                raise self.unavailable(k)
        if o.get("effort") in ("low", "high"):
            raise self.unavailable("effort")
        if o.get("dry_run"):
            # claude's headless read-only shape: no permission grants at
            # all — with --permission-prompts none, anything that would
            # prompt (every edit/write) is denied instead
            if o["auto"]:
                o = dict(o, auto=False)
        full_prompt = self._inline_skills(full_prompt, skill_files,
                                          o.get("skills_budget"))
        cmd = ["claude"]
        if o["model"]:
            cmd += ["--model", o["model"]]
        if o["auto"]:
            # acceptEdits auto-approves file edits; Bash rides along in
            # the allowedTools allowlist (permission rule syntax)
            cmd += ["--permission-mode", "acceptEdits",
                    "--allowedTools", "Read,Edit,Bash"]
        # always unattended: anything that would prompt is denied
        # instead (requires CLI >= 2.1.259; in a -p run with no host
        # these requests are denied either way, so it is safe headless)
        cmd += ["--permission-prompts", "none"]
        if o["session"]:
            cmd += ["--resume", o["session"]]
        cmd += ["--output-format", "json", "-p", full_prompt]
        return cmd, full_prompt

    def parse_output(self, stdout, want_stats):
        """Locate the last JSON result line; extract cost and token usage."""
        # --output-format json: one JSON object on stdout with at
        # minimum result, session_id, total_cost_usd and usage fields.
        obj = self._find_result_object(stdout)
        if obj is None:
            # not JSON (CLI failure text lands on stdout) — pass through
            return stdout.strip(), None
        answer = (obj.get("result") or "").strip()
        if not want_stats:
            return answer, None
        info = {
            "model_s": None,  # claude reports cost and tokens, not seconds
            "parts": 1 if answer else 0,
            "chars": len(answer),
            "session": obj.get("session_id"),
            "cost_usd": obj.get("total_cost_usd"),
        }
        usage = obj.get("usage") or {}
        if usage:
            info.update({
                "input_tokens": usage.get("input_tokens"),
                "cached_input_tokens": usage.get("cache_read_input_tokens"),
                "output_tokens": usage.get("output_tokens"),
            })
        return answer, info

    @staticmethod
    def _find_result_object(stdout):
        """The last stdout line holding a JSON object with result, if any."""
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                cand = json.loads(line)
            except ValueError:
                continue
            if isinstance(cand, dict) and "result" in cand:
                return cand
        return None


register_backend("opencode", _OpenCodeBackend)
register_backend("codex", _CodexBackend)
register_backend("pi", _PiBackend)
register_backend("openhands", _OpenHandsBackend)
register_backend("claude", _ClaudeBackend)
