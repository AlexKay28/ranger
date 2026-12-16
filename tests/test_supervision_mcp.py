"""Optional transport integration using the official MCP client over stdio."""

import asyncio
import sys

import pytest


def test_stdio_parent_session():
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def exercise():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "rangers", "mcp", "rangers.recipes.supervised:pipelines"],
        )
        async with stdio_client(params) as streams:  # noqa: SIM117 - Python 3.9
            async with ClientSession(*streams) as client:
                await client.initialize()

                async def call(tool, **args):
                    reply = await client.call_tool("rangers." + tool, args)
                    assert not reply.isError, reply
                    return reply.structuredContent

                assert (await call("pipelines"))["pipelines"] == ["invoice"]
                assert (await client.call_tool("rangers.start", {"pipeline": "missing"})).isError
                first = await call("start", pipeline="invoice")
                assert first["status"] == "running"
                key = first["run_id"]
                assert (await call("tell", run_id=key, message="test"))["delivery"] == "queued"
                await call("pause", run_id=key)
                await call("resume", run_id=key)
                assert (await call("status", run_id=key))["run_id"] == key
                while (report := await call("result", run_id=key))["status"] == "running":
                    await asyncio.sleep(0.03)
                assert report["achieved"] and report["attempts"] == 2
                assert "trace" not in report
                events = await call("events", run_id=key, after=first["cursor"])
                assert events["events"][-1]["kind"] == "session.succeeded"
                second = await call("start", pipeline="invoice")
                assert (await call("stop", run_id=second["run_id"]))["status"] == "cancelled"

    asyncio.run(asyncio.wait_for(exercise(), 20))
