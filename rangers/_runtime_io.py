"""Cancellable commands and explicitly registered Python tools for the runtime."""

from __future__ import annotations

import asyncio
import inspect
import json
import math
import os
import re
import signal
from tempfile import TemporaryFile
from typing import get_type_hints

from ._live import active, activity
from .process import _descendants
from .results import RangerHarnessError, _GateResult


async def terminate(proc):
    if proc.returncode is None:
        children = _descendants(proc.pid)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        for pid in children:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    await proc.wait()


async def gate(command, cwd, timeout):
    if not isinstance(command, str) or not command.strip():
        raise ValueError("Expected a nonempty host command")
    with TemporaryFile() as log:
        proc = await asyncio.create_subprocess_shell(
            command,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
        try:
            code = await asyncio.wait_for(proc.wait(), timeout)
        except asyncio.TimeoutError:
            code = None
        finally:
            await terminate(proc)
        log.seek(max(0, log.tell() - 16000))
        return _GateResult(code, log.read(16000).decode("utf-8", "replace"))


async def _follow(proc, out, emit):
    """Tail complete CLI records without moving the child's file offset."""
    offset = 0
    partial = b""
    panel = active.get()
    while True:
        finished = proc.returncode is not None
        chunk = os.pread(out.fileno(), 65536, offset)
        if not chunk:
            if finished:
                return proc.returncode
            await asyncio.sleep(0.05)
            continue
        offset += len(chunk)
        *lines, partial = (partial + chunk).split(b"\n")
        if len(partial) > 65536:
            partial = b"!"  # Ignore oversized activity records, preserve output for parsing.
        for raw in lines:
            line = raw.decode("utf-8", "replace")
            info = activity(line, details=False)
            if info:
                emit("activity." + info[0].lower(), info[1])
            if panel:
                panel.feed(line)
        await asyncio.sleep(0)


async def cli(worker, prompt, emit):
    adapter, options, cmd, env, stats, _ = worker._prepare_run(
        prompt, "goal", {"memory": False, "retries": 0}
    )
    with TemporaryFile() as out, TemporaryFile() as err:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=options["cwd"],
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            code = await _follow(proc, out, emit)
        finally:
            await terminate(proc)
        if code:
            raise RangerHarnessError(f"{worker.backend} exited with code {code}")
        out.seek(0)
        answer, usage = adapter.parse_output(out.read().decode("utf-8", "replace"), stats)
        worker.last = usage or {}
        return answer.strip()


_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean"}


class Tool:
    def __init__(self, func):
        self.func = func
        self.name = func.__name__
        if not re.fullmatch(r"[a-zA-Z_]\w{0,63}", self.name, re.ASCII):
            raise ValueError("Invalid tool name")
        self.signature = inspect.signature(func)
        self.types = get_type_hints(func)
        properties, required = {}, []
        for name, param in self.signature.parameters.items():
            kind = self.types.get(name)
            if kind not in _TYPES or param.kind not in (
                param.KEYWORD_ONLY,
                param.POSITIONAL_OR_KEYWORD,
            ):
                raise TypeError("Tool parameters must be named and typed str, int, float or bool")
            properties[name] = {"type": _TYPES[kind]}
            if param.default is param.empty:
                required.append(name)
        self.spec = {
            "type": "function",
            "name": self.name,
            "description": inspect.getdoc(func) or self.name,
            "inputSchema": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        }

    async def call(self, arguments):
        if not isinstance(arguments, dict):
            raise TypeError("Arguments must be an object")
        self.signature.bind(**arguments)
        for key, value in arguments.items():
            expected = self.types[key]
            if type(value) is not expected and not (expected is float and type(value) is int):
                raise TypeError(f"Invalid argument type for {key}")
            if type(value) is float and not math.isfinite(value):
                raise ValueError("Expected a finite number")
        if inspect.iscoroutinefunction(self.func):
            result = await self.func(**arguments)
        else:
            result = await asyncio.to_thread(self.func, **arguments)
        encoded = json.dumps(result, allow_nan=False)
        if len(encoded) > 65536:
            raise ValueError("Tool response exceeds 64 KiB")
        return encoded
