"""One private Codex App Server process and ephemeral thread per runtime session."""

from __future__ import annotations

import asyncio
import json
import os

from ._live import active
from ._runtime_io import terminate
from .results import RangerHarnessError, RangerProtocolError


def _text(value):
    return [{"type": "text", "text": value}]


class CodexSession:
    def __init__(self, session):
        self.session = session
        self.proc = self.thread = self.turn = None
        self.serial = 0
        self.pending = {}
        self.previous_usage = {}

    async def _send(self, **message):
        self.proc.stdin.write(json.dumps(message, allow_nan=False).encode() + b"\n")
        await self.proc.stdin.drain()

    async def _request(self, method, **params):
        self.serial += 1
        seq = self.serial
        await self._send(id=seq, method=method, params=params)
        return seq

    async def _read(self):
        line = await self.proc.stdout.readline()
        if not line:
            raise RangerHarnessError("Codex App Server disconnected")
        try:
            msg = json.loads(line)
        except ValueError as exc:
            raise RangerProtocolError("Malformed App Server message") from exc
        if not isinstance(msg, dict):
            raise RangerProtocolError("Expected an App Server object")
        return msg

    async def _rpc(self, method, **params):
        seq = await self._request(method, **params)
        while True:
            msg = await self._read()
            if "method" in msg:
                if "id" in msg:
                    await self._reject(msg["id"])
                continue
            if msg.get("id") != seq:
                continue
            if "error" in msg:
                raise RangerProtocolError(f"Codex rejected {method}")
            return msg["result"]

    async def open(self):
        agent = self.session.agent
        self.proc = await asyncio.create_subprocess_exec(
            "codex",
            "app-server",
            cwd=self.session._worker.cwd,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            limit=8 * 1024 * 1024,
        )
        await self._rpc(
            "initialize",
            clientInfo={"name": "rangers", "version": "1"},
            capabilities={"experimentalApi": True},
        )
        await self._send(method="initialized")
        params = {
            "model": agent.model,
            "ephemeral": True,
            "approvalPolicy": "never",
            "sandbox": "workspace-write" if agent.auto else "read-only",
            "cwd": self.session._worker.cwd or os.getcwd(),
        }
        if self.session._tools:
            params["dynamicTools"] = [t.spec for t in self.session._tools.values()]
        reply = await self._rpc("thread/start", **params)
        self.thread = reply["thread"]["id"]
        self.session._emit("thread.started")

    async def steer(self, text):
        if not self.turn:
            return False
        # Install the waiter before drain() yields to the single protocol reader.
        seq = self.serial + 1
        future = asyncio.get_running_loop().create_future()
        self.pending[seq] = future
        try:
            await self._request(
                "turn/steer", threadId=self.thread, expectedTurnId=self.turn, input=_text(text)
            )
            return await asyncio.wait_for(future, 5)
        except asyncio.TimeoutError:
            raise RangerProtocolError("Steering acknowledgement timed out") from None
        finally:
            self.pending.pop(seq, None)

    async def _reject(self, seq):
        await self._send(id=seq, error={"code": -32601, "message": "Unsupported host request"})

    async def _tool(self, seq, params):
        name = params.get("tool")
        tool = self.session._tools.get(name) if isinstance(name, str) else None
        if not tool or params.get("namespace"):
            await self._reject(seq)
            return False
        self.session._emit("tool.started", name)
        panel = active.get()
        if panel:
            panel.feed(
                json.dumps({"part": {"type": "tool", "tool": name, "state": {"status": "running"}}})
            )
        try:
            text = await tool.call(params.get("arguments"))
            ok = True
        except Exception as exc:  # noqa: BLE001 - keep host tool exceptions private
            text, ok = type(exc).__name__, False
        self.session._emit("tool.finished" if ok else "tool.failed", name)
        await self._send(
            id=seq, result={"success": ok, "contentItems": [{"type": "inputText", "text": text}]}
        )
        return True

    def _usage(self, data):
        total = data["tokenUsage"]["total"]
        for key, field in (
            ("inputTokens", "input_tokens"),
            ("outputTokens", "output_tokens"),
            ("cachedInputTokens", "cached_input_tokens"),
            ("reasoningOutputTokens", "reasoning_tokens"),
        ):
            if key in total:
                self.session._worker.last[field] = total[key] - self.previous_usage.get(key, 0)
        return total

    async def execute(self, prompt):
        if self.proc is None:
            await self.open()
        if self.session._feedback:
            prompt += "\n\n" + "\n\n".join(self.session._feedback)
            self.session._feedback.clear()
        reply = await self._rpc(
            "turn/start",
            threadId=self.thread,
            input=_text(prompt),
            effort=self.session.agent.effort,
        )
        self.turn = reply["turn"]["id"]
        self.session._emit("turn.started")
        messages = []
        usage = None
        calls = 0
        try:
            while True:
                msg = await self._read()
                method, seq = msg.get("method"), msg.get("id")
                if method is None:
                    waiter = self.pending.get(seq)
                    if waiter and not waiter.done():
                        reply = msg.get("result")
                        waiter.set_result(
                            isinstance(reply, dict) and reply.get("turnId") == self.turn
                        )
                    continue
                params = msg.get("params", {})
                turn = params.get("turn", {})
                if (
                    params.get("threadId") != self.thread
                    or params.get("turnId", turn.get("id")) != self.turn
                ):
                    if seq is not None:
                        await self._reject(seq)
                    continue
                if seq is not None:
                    if method == "item/tool/call":
                        if await self._tool(seq, params):
                            calls += 1
                    else:
                        await self._reject(seq)
                elif method == "thread/tokenUsage/updated":
                    usage = self._usage(params)
                elif method in ("item/started", "item/completed"):
                    item = params["item"]
                    kind = item.get("type")
                    if kind in ("commandExecution", "mcpToolCall", "fileChange", "webSearch"):
                        self.session._emit(method.replace("item/", "activity."), kind)
                        if method == "item/started":
                            calls += 1
                        panel = active.get()
                        if panel:
                            panel.feed(
                                json.dumps(
                                    {
                                        "type": method.replace("/", "."),
                                        "item": {
                                            "type": {
                                                "commandExecution": "command_execution",
                                                "fileChange": "file_change",
                                                "mcpToolCall": "mcp_tool_call",
                                                "webSearch": "web_search",
                                            }[kind]
                                        },
                                    }
                                )
                            )
                    if method == "item/completed" and kind == "agentMessage":
                        messages.append(item["text"])
                        panel = active.get()
                        if panel and item.get("phase") == "commentary":
                            panel.feed(
                                json.dumps(
                                    {
                                        "type": "item.completed",
                                        "item": dict(item, type="agent_message"),
                                    }
                                )
                            )
                elif method == "turn/completed":
                    if turn.get("status") != "completed":
                        raise RangerHarnessError("Codex turn did not complete successfully")
                    if usage is not None:
                        self.previous_usage = usage
                    self.session._worker.last.update(tool_calls=calls)
                    self.session._emit("turn.completed")
                    return "\n".join(messages)
        except asyncio.CancelledError:
            try:
                await asyncio.wait_for(
                    self._request("turn/interrupt", threadId=self.thread, turnId=self.turn), 1
                )
            except (OSError, asyncio.TimeoutError):
                pass
            await self.close()
            raise
        finally:
            self.turn = None
            for waiter in self.pending.values():
                if not waiter.done():
                    waiter.set_result(False)

    async def close(self):
        if self.proc is None:
            return
        proc = self.proc
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.communicate(), 1)
        except (OSError, asyncio.TimeoutError, ValueError):
            await terminate(proc)
        finally:
            self.proc = None
