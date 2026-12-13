"""A single, bounded stderr panel for one foreground run."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
import unicodedata
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .terminal import _Spinner


active = ContextVar("rangers_live", default=None)
_owner = threading.Lock()
_COLORS = {"muted": "90", "accent": "1;96", "pass": "92", "fail": "91",
           "waiting": "90", "running": "96", "blocked": "93", "label": "1;97",
           "retry": "93", "model": "95", "focus": "1;30;106"}
_MARKS = {"pass": "✓", "fail": "✗", "waiting": "○", "blocked": "⊘", "retry": "↻"}


def _cells(ch):
    return 0 if unicodedata.combining(ch) else 1 + (unicodedata.east_asian_width(ch) in "WF")


def _width(text):
    return sum(map(_cells, text))


def _fit(text, width):
    """Clip plain text to terminal cells before adding our own escape codes."""
    out = []
    used = 0
    for ch in str(text):
        if not ch.isprintable():
            ch = " "
        size = _cells(ch)
        if used + size > width:
            while out and used >= width:
                used -= _cells(out.pop())
            return "".join(out) + "…" if width > 0 else ""
        out.append(ch)
        used += size
    return "".join(out)


def _tool_name(name):
    return name if isinstance(name, str) and re.fullmatch(r"[\w.:-]{1,60}", name) else "tool"


def _program(command):
    # Only show familiar executable names, never command arguments or paths.
    if isinstance(command, str):
        match = re.match(r"(?:[\w./-]*/)?(python3?|pytest|git|grep|npm|node|cargo|uv|rg|test|go|ruff|make)(?=\s|$)", command)
        if match:
            return match.group(1)
    return "shell"


def activity(line, details):
    """Whitelist public CLI events. Never display reasoning, arguments or tool output."""
    try:
        event = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(event, dict):
        return None
    kind = event.get("type")
    item = event.get("item")
    if kind in ("item.started", "item.updated", "item.completed") and isinstance(item, dict):
        name = item.get("type")
        if name == "agent_message":
            if details and item.get("phase") == "commentary" and isinstance(item.get("text"), str):
                return "Update", item["text"][:256]
            return "Agent", "Writing response"
        if name == "command_execution":
            tool = _program(item.get("command"))
        elif name == "mcp_tool_call":
            tool = _tool_name(item.get("tool"))
        elif name == "file_change":
            tool = "Edit files"
        elif name == "web_search":
            tool = "Web search"
        else:
            return None
        status = "finished" if kind == "item.completed" else "running"
        if item.get("status") == "failed" or item.get("exit_code"):
            status = "failed"
        return "Tool", f"{tool} · {status}"
    part = event.get("part")
    if isinstance(part, dict) and part.get("type") == "tool":
        state = part.get("state")
        status = state.get("status") if isinstance(state, dict) else None
        if status not in ("pending", "running", "completed", "error"):
            status = "active"
        return "Tool", f"{_tool_name(part.get('tool'))} · {status}"
    if details and kind == "text" and isinstance(part, dict) and part.get("type") == "text":
        if isinstance(part.get("text"), str):
            return "Update", part["text"][:256]
    return None


@dataclass
class _Row:
    name: str
    state: str = "waiting"
    note: str = ""
    seconds: float = 0
    attempts: int = 0
    limit: int = 0
    failure: str = ""


class Panel:
    def __init__(self, title, stream):
        self.title = title
        self.stream = stream
        self.color = "NO_COLOR" not in os.environ
        self.details = os.getenv("RANGERS_DETAILS") == "1"
        self.groups = []
        self.index = 0
        self.current = None
        self.status = "running"
        self.started = self.since = time.monotonic()
        self.calls = []
        self.cap = None
        self.event = None
        self.height = 0
        self.stop = threading.Event()
        self.lock = threading.Lock()

    def add(self, name, model, plan, depends=()):
        """Compile step rows before any worker starts."""
        rows = {}
        for step in plan["steps"]:
            key = step["name"]
            label = key
            if re.fullmatch(r"accept:\d+", key):
                label = f"Acceptance {key.split(':')[1]} · {_program(step.get('gate'))}"
            elif model == "host" and re.fullmatch(r"verify-\d+", key):
                label = f"Verify {key.split('-')[1]} · {_program(step.get('gate'))}"
            rows[key] = _Row(label, limit=min(step.get("max_iter", 0), plan.get("max_attempts", 0)))
        for i, command in enumerate(plan.get("final_checks", ()), 1):
            rows[f"final_check:{i}"] = _Row(f"Final check {i} · {_program(command)}")
        self.groups.append((name, model, depends, rows))
        if len(self.groups) == 1:
            self.cap = plan.get("max_cost")
        else:
            self.cap = None

    @property
    def rows(self):
        return self.groups[self.index][3]

    def begin(self, request):
        with self.lock:
            self.current = row = self.rows[request["step"]]
            self.since = time.monotonic()
            self.event = None
            row.state = "running"
            if request["kind"] == "goal":
                row.attempts = request["attempt"]
                stage = "Retry" if row.attempts > 1 else "Working"
                row.note = f"{stage} {row.attempts}/{row.limit}"
                if row.failure:
                    row.note += f" · {row.failure}"
            elif request["kind"] == "decision":
                row.note = "Choosing"
            else:
                row.note = "Rechecking" if row.attempts else "Checking"
                self.event = ("Gate", _program(request.get("command")))

    def observe(self, action):
        with self.lock:
            row = self.current
            row.seconds += action["elapsed_seconds"]
            if action["kind"] != "gate":
                self.calls.append(action)
                self.since = time.monotonic()
            elif action["code"] == 0:
                row.state = "pass"
                row.note = "Verified"
            else:
                row.state = "retry"
                row.failure = "timeout" if action["code"] is None else f"exit {action['code']}"
                row.note = row.failure

    def finish(self, result):
        rows = self.rows
        with self.lock:
            if not result.achieved:
                row = rows[result.failed_step]
                row.state = "fail"
                row.note = result.get("stop_reason") or row.note or "Failed"
                self.status = "fail"
            for row in rows.values():
                if row.state == "waiting":
                    row.state, row.note = "blocked", "Skipped"
            self.current = None
            self.event = None

    def block(self, index):
        rows = self.groups[index][3]
        with self.lock:
            for row in rows.values():
                row.state, row.note = "blocked", "Blocked"

    def feed(self, line):
        update = activity(line, self.details)
        if update:
            with self.lock:
                self.event = update

    def decision(self, result):
        self.observe(result.metrics)
        with self.lock:
            self.current.state = "pass"
            self.current.note = result.choice

    def paint(self, text, color):
        return f"\033[{_COLORS[color]}m{text}\033[0m" if self.color else text

    def _stats(self):
        parts = ["1 call" if len(self.calls) == 1 else f"{len(self.calls)} calls"]
        if self.calls:
            tokens = [c.get(key) for c in self.calls for key in ("input_tokens", "output_tokens")]
            if None not in tokens:
                parts.append(f"{sum(tokens):,} tokens")
            amounts = [c.get("cost_usd") for c in self.calls]
            if None in amounts:
                parts.append("cost unknown")
            elif all(c.get("cost_source") == "offline" for c in self.calls):
                parts.append("offline")
            else:
                prefix = "est. " if any(c.get("cost_source") == "estimated" for c in self.calls) else ""
                parts.append(f"{prefix}${sum(amounts):.4f}")
        if self.cap is not None:
            parts.append(f"cap ${self.cap:g}")
        return "  ·  ".join(parts)

    def lines(self, width, height, final=False):
        now = time.monotonic()
        elapsed = now - self.started
        frame = _Spinner.FRAMES[int(elapsed * 10) % len(_Spinner.FRAMES)]
        paint = self.paint
        tone = self.status if final else "running"
        badge = {"running": "LIVE", "pass": "DONE", "fail": "FAILED"}[tone]
        clock = f"{int(elapsed // 60):02d}:{elapsed % 60:04.1f}"
        title = _fit(self.title, width - 29)
        head = "  " + paint("◆ RANGERS", "accent") + "  " + paint(title, "label")
        gap = width - 18 - _width(title) - len(badge) - len(clock)
        head += " " * max(1, gap) + paint(badge, tone) + "  " + paint(clock, "muted")
        body = []
        focus = 0
        total = done = 0
        for idx, (name, model, deps, rows) in enumerate(self.groups, 1):
            label = f"{idx:02d}  {name}"
            if deps:
                label += "  ← " + ", ".join(deps)
            model = _fit(model, width // 3)
            body.append("  " + paint(_fit(label, width - _width(model) - 7), "label")
                        + paint(f"  · {model}", "model"))
            for i, row in enumerate(rows.values(), 1):
                total += 1
                done += row.state == "pass"
                if row is self.current or (final and row.state == "fail"):
                    focus = len(body)
                mark = _MARKS.get(row.state, frame)
                branch = "╰─" if i == len(rows) else "├─"
                note = row.note
                if row.attempts and row.state != "running":
                    note += f" · {row.attempts}×"
                sec = row.seconds + (now - self.since if row.state == "running" else 0)
                timing = f" {sec:5.1f}s" if sec and width >= 60 else ""
                right = _fit(note, min(25, width // 2)) + timing
                space = max(1, width - 11 - _width(right))
                left = _fit(row.name, space)
                padding = " " * (space - _width(left))
                if row.state == "running":
                    line = paint(f" {mark} {left}{padding}{right} ", "focus")
                else:
                    line = paint(f" {mark} {left}", row.state) + padding + paint(right, row.state)
                body.append("    " + paint(branch, "muted") + line)
        footer = []
        if not final:
            waiting = "Waiting for model" if self.current else "Preparing"
            kind, text = self.event or ("Now", waiting)
            footer.append("  " + paint(f"{kind:<7}", "accent") + _fit(text, width - 10))
        filled = int(10 * done / max(total, 1))
        bar = paint("━" * filled, "pass") + paint("─" * (10 - filled), "muted")
        counts = f"{done}/{total}"
        footer.append(f"  {bar}  {counts}  " + paint(_fit(self._stats(), width - 16 - len(counts)), "label"))
        limit = max(1, height - 2 - len(footer))
        start = min(max(0, focus - limit // 2), max(0, len(body) - limit))
        rule = f"  rows {start+1}–{start+limit} of {len(body)}  " if limit < len(body) else "  "
        rule += "─" * (width - len(rule) - 1)
        return [head, paint(rule, "muted"), *body[start:start+limit], *footer]

    def draw(self, final=False):
        with self.lock:
            cols, rows = shutil.get_terminal_size((88, 24))
            if cols < 40 or rows < 7:
                return
            lines = self.lines(min(cols - 1, 100), rows - 1, final)
            self.height = min(self.height, rows - 1)
            up = f"\033[{self.height}A" if self.height else ""
            blank = max(0, self.height - len(lines))
            text = "".join("\r\033[2K" + line + "\n" for line in lines + [""] * blank)
            try:
                self.stream.write(up + text)
                self.stream.flush()
                self.height = len(lines) + blank
            except (OSError, ValueError):
                self.stop.set()

    def animate(self):
        while not self.stop.wait(0.1):
            self.draw()


@contextmanager
def live(title, pretty, groups):
    """Own the terminal for one run. Nested or concurrent runs stay quiet."""
    stream = sys.stderr
    if (not pretty or not getattr(stream, "isatty", lambda: False)()
            or os.environ.get("TERM") == "dumb" or not _owner.acquire(blocking=False)):
        token = active.set(False)
        try:
            yield None
        finally:
            active.reset(token)
        return
    try:
        panel = Panel(title, stream)
        for group in groups:
            panel.add(*group)
        token = active.set(panel)
        thread = threading.Thread(target=panel.animate, daemon=True)
        try:
            panel.draw()
            thread.start()
            yield panel
        except BaseException as exc:
            with panel.lock:
                panel.status = "fail"
                if panel.current:
                    panel.current.state = "fail"
                    panel.current.note = type(exc).__name__
            raise
        finally:
            active.reset(token)
            panel.stop.set()
            if thread.is_alive():
                thread.join()
            if panel.status == "running":
                panel.status = "pass"
            elif panel.current:
                for _, _, _, rows in panel.groups:
                    for row in rows.values():
                        if row.state == "waiting":
                            row.state, row.note = "blocked", "Skipped"
            panel.draw(final=True)
    finally:
        _owner.release()


def progress(message: str) -> None:
    """Show a short, public status from a callback in the current live panel."""
    panel = active.get()
    if panel:
        with panel.lock:
            panel.event = ("Update", str(message)[:256])
