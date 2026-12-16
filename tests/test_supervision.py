"""Public async supervision, cancellation and verification contracts."""

import asyncio
import json
import os
import sys
import textwrap

import pytest

from rangers import Agent, Budget, Goal, RangerHarnessError, Runtime, ScriptedBackend


def fixture(root, responses=(), **kwargs):
    return Agent("fixture", cwd=root, backend=ScriptedBackend(responses), **kwargs)


def test_independent_sessions_and_cursors(tmp_path):
    async def exercise():
        rt = Runtime()
        a, b = [rt.start(fixture(tmp_path), Goal("check", ["true"])) for _ in range(2)]
        a.pause()
        assert (await b.result()).achieved and a.status == "paused"
        assert a.id != b.id and a.events()[-1].kind == "session.paused"
        cursor = a.events()[-1].seq
        a.resume()
        result = await a.result()
        assert result.attempts == 0 and result.achieved
        assert a.plan.replay_trace(result.trace).achieved
        assert [e.seq for e in a.events(cursor)] == list(range(cursor + 1, len(a.events()) + 1))
        assert not [e for e in b.events() if e.kind == "session.paused"]
        with pytest.raises(RuntimeError):
            await a.tell("late")

    asyncio.run(exercise())


def test_feedback_hooks_and_jsonl(tmp_path, capsys):
    async def exercise():
        rt = Runtime(output="jsonl", budget=Budget(max_attempts=2))
        ready = asyncio.Event()
        seen = []

        @rt.watch(every=0.01)
        async def watch(ctx):
            seen.append(await ctx.tell("private checker note"))
            seen.append(await ctx.tell("private checker note"))
            ready.set()

        @rt.on("budget.warning")
        async def warn(ctx):
            await ctx.tell("final call")

        async def first(prompt):
            await ready.wait()
            return "private report"

        def fix(prompt):
            assert prompt.count("private checker note") == 1 and "final call" in prompt
            (tmp_path / "ok").touch()
            return "repaired"

        run = await rt.run(fixture(tmp_path, [first, fix]), Goal("private goal", ["test -f ok"]))
        assert run.achieved and run.attempts == 2 and seen[:2] == ["queued", "duplicate"]

    asyncio.run(asyncio.wait_for(exercise(), 3))
    captured = capsys.readouterr()
    assert "private" not in captured.err and "\033" not in captured.err
    assert [json.loads(line)["kind"] for line in captured.err.splitlines()][
        -1
    ] == "session.succeeded"


@pytest.mark.parametrize("actually_fixed", [False, True])
def test_watcher_stops_and_verifies(tmp_path, actually_fixed):
    async def exercise():
        rt = Runtime()
        finished = asyncio.Event()

        async def work(prompt):
            try:
                await asyncio.sleep(10)
            finally:
                finished.set()

        @rt.watch(every=0.01)
        async def checker(ctx):
            if actually_fixed:
                (tmp_path / "ok").touch()
            await ctx.stop("ready")

        session = rt.start(fixture(tmp_path, [work]), Goal("verify", ["test -f ok"]))
        run = await session.result()
        assert finished.is_set() and run.achieved == actually_fixed
        assert run.attempts == 1 and run.metrics.gate_calls == (3 if actually_fixed else 2)
        assert session.plan.replay_trace(run.trace).achieved == actually_fixed
        if not actually_fixed:
            assert run.stop_reason == "host_stop"

    asyncio.run(asyncio.wait_for(exercise(), 3))


def test_deadline_and_cost_admission(tmp_path):
    async def exercise():
        agent = fixture(tmp_path)
        task = Goal("task", ["false"])
        blocked = await Runtime(budget=Budget(max_cost=0, max_call_cost=0.1)).run(agent, task)
        assert blocked.stop_reason == "max_cost" and not agent.backend.prompts
        for command in ["sleep 30", "false"]:

            async def idle(prompt):
                await asyncio.sleep(30)

            s = Runtime(budget=Budget(max_seconds=0.1)).start(
                fixture(tmp_path, [idle]), Goal("task", [command])
            )
            result = await s.result()
            assert result.stop_reason == "total_timeout" and not result.achieved
            assert not s.plan.replay_trace(result.trace).achieved

    asyncio.run(asyncio.wait_for(exercise(), 4))


def test_watcher_failure_cleans_worker(tmp_path):
    async def exercise():
        rt = Runtime()
        cleaned = asyncio.Event()

        async def work(prompt):
            try:
                await asyncio.sleep(30)
            finally:
                cleaned.set()

        @rt.watch(every=0.01)
        async def watcher(ctx):
            raise RuntimeError("checker error")

        with pytest.raises(RuntimeError, match="checker error") as caught:
            await rt.run(fixture(tmp_path, [work]), Goal("task", ["false"]))
        assert cleaned.is_set() and caught.value.metrics.goal_calls == 1

    asyncio.run(asyncio.wait_for(exercise(), 3))


def test_cancel_cli_process(tmp_path, monkeypatch):
    binary = tmp_path / "codex"
    binary.write_text(
        f"#!{sys.executable}\nimport os,time\nopen('pid','w').write(str(os.getpid()))\ntime.sleep(30)"
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    async def exercise():
        s = Runtime().start(Agent("test", backend="codex", cwd=tmp_path), Goal("task", ["false"]))
        while not (tmp_path / "pid").exists() or not (tmp_path / "pid").read_text():
            await asyncio.sleep(0.01)
        await s.cancel()
        assert s.status == "cancelled"
        with pytest.raises(ProcessLookupError):
            os.kill(int((tmp_path / "pid").read_text()), 0)

    asyncio.run(asyncio.wait_for(exercise(), 4))


def test_tool_contract():
    from rangers._runtime_io import Tool

    async def add(value: int, increment: int = 1):
        """Add an increment."""
        return value + increment

    tool = Tool(add)
    assert tool.spec["inputSchema"]["required"] == ["value"]
    assert asyncio.run(tool.call({"value": 2})) == "3"
    for payload in [{}, {"value": True}, {"value": "3"}, {"value": 3, "extra": 1}]:
        with pytest.raises(TypeError):
            asyncio.run(tool.call(payload))
    with pytest.raises(TypeError):

        def untyped(x):
            return x

        Runtime().tool(untyped)


def fake_server(root, monkeypatch, extra):
    script = root / "codex"
    script.write_text(
        f"#!{sys.executable}\n"
        + textwrap.dedent("""
        import sys, json, pathlib
        def read():
            return json.loads(sys.stdin.readline())
        def send(**fields):
            print(json.dumps(fields), flush=True)
        def request(name, result):
            msg = read()
            assert msg["method"] == name, msg
            send(id=msg["id"], result=result)
            return msg["params"]
        request("initialize", {})
        assert read()["method"] == "initialized"
        thread = request("thread/start", {"thread":{"id":"t"}})
        assert thread["sandbox"] == "read-only"
        request("turn/start", {"turn":{"id":"a"}})
        ids = dict(threadId="t", turnId="a")
    """)
        + textwrap.dedent(extra)
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(root) + os.pathsep + os.environ["PATH"])


def test_codex_live_steering_and_tools(tmp_path, monkeypatch):
    fake_server(
        tmp_path,
        monkeypatch,
        """
        assert thread["dynamicTools"][0]["inputSchema"]["properties"]["value"]["type"]=="integer"
        send(method="item/tool/call",id=22,params=dict(**ids,tool="private",arguments={}))
        assert "error" in read()
        send(method="item/tool/call",id=23,params=dict(**ids,tool="double",arguments={"value":"oops"}))
        assert not read()["result"]["success"]
        send(method="item/tool/call",id=24,params=dict(**ids,tool="double",arguments={"value":5}))
        assert read()["result"]["contentItems"][0]["text"]=="10"
        pathlib.Path("ready").touch()
        send(method="turn/completed", params=dict(threadId="other", turn={"id":"a","status":"completed"}))
        steering = request("turn/steer", {"turnId":"a"})
        assert steering["expectedTurnId"]=="a" and "adjust" in steering["input"][0]["text"]
        pathlib.Path("ok").touch()
        send(method="thread/tokenUsage/updated",params=dict(**ids,tokenUsage={"total":{"inputTokens":12,"outputTokens":5}}))
        send(method="item/completed",params=dict(**ids,item={"type":"agentMessage","text":"done"}))
        send(method="turn/completed",params=dict(threadId="t",turn={"id":"a","status":"completed"}))
    """,
    )

    async def exercise():
        rt = Runtime(transport="codex-app-server")

        @rt.tool
        def double(value: int):
            return 2 * value

        @rt.watch(every=0.01)
        async def checker(ctx):
            if (tmp_path / "ready").exists():
                await ctx.tell("adjust invoice")

        s = rt.start(
            Agent("test", backend="codex", auto=False, cwd=tmp_path), Goal("task", ["test -e ok"])
        )
        run = await s.result()
        assert run.achieved and run.tokens["input_tokens"] == 12
        kinds = [e.kind for e in s.events()]
        assert "tool.failed" in kinds and "tool.finished" in kinds
        assert run.metrics.tool_calls == 2 and "feedback.delivered" in kinds

    asyncio.run(asyncio.wait_for(exercise(), 4))


def test_codex_interrupt(tmp_path, monkeypatch):
    fake_server(
        tmp_path,
        monkeypatch,
        """
        pathlib.Path("ready").touch()
        msg = read()
        assert msg["method"]=="turn/interrupt" and msg["params"]==ids
        pathlib.Path("interrupted").touch()
    """,
    )

    async def exercise():
        rt = Runtime(transport="codex-app-server")
        s = rt.start(
            Agent("test", backend="codex", auto=False, cwd=tmp_path), Goal("task", ["false"])
        )
        while not (tmp_path / "ready").exists():
            await asyncio.sleep(0.01)
        await s.cancel()
        assert (tmp_path / "interrupted").exists() and s.status == "cancelled"

    asyncio.run(asyncio.wait_for(exercise(), 4))


def test_codex_disconnect(tmp_path, monkeypatch):
    fake_server(tmp_path, monkeypatch, "sys.exit(1)")
    with pytest.raises(RangerHarnessError, match="disconnected"):
        asyncio.run(
            Runtime(transport="codex-app-server").run(
                Agent("test", backend="codex", auto=False, cwd=tmp_path), Goal("task", ["false"])
            )
        )


def test_cli_feedback_and_accounting(tmp_path, monkeypatch):
    binary = tmp_path / "codex"
    binary.write_text(
        f"#!{sys.executable}\n"
        + textwrap.dedent("""
        import sys, json, pathlib
        assert 'private feedback' in sys.argv[-1]
        import time
        print(json.dumps({"type":"item.started","item":{"type":"command_execution","command":"git show private"}}), flush=True)
        while not pathlib.Path("observed").exists():
            time.sleep(.01)
        pathlib.Path("ok").touch()
        print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":"done"}}))
        print(json.dumps({"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":5}}))
    """)
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])

    async def exercise():
        rt = Runtime(budget=Budget(max_cost=0.1, max_call_cost=0.1))

        @rt.on("budget.warning")
        async def hook(ctx):
            await ctx.tell("private feedback")

        agent = Agent("demo", backend="codex", cwd=tmp_path, estimated_call_usd=0.1)
        session = rt.start(agent, Goal("fix", ["test -f ok"]))
        while not any(e.kind == "activity.tool" for e in session.events()):
            await asyncio.sleep(0.01)
        assert session.status == "running" and "private" not in repr(session.events())
        (tmp_path / "observed").touch()
        result = await session.result()
        assert result.achieved and result.cost_usd == 0.1 and result.tokens["input_tokens"] == 10

    asyncio.run(asyncio.wait_for(exercise(), 4))


def test_failed_tool_is_private_and_registries_are_isolated():
    from rangers._runtime_io import Tool

    def explode(x: int):
        raise ValueError("private detail")

    with pytest.raises(ValueError):
        asyncio.run(Tool(explode).call({"x": 1}))
    rt = Runtime()
    rt.tool(explode)
    with pytest.raises(ValueError):
        rt.tool(explode)
    with pytest.raises(ValueError, match="codex-app-server"):
        rt.start(Agent("test", backend="codex"), Goal("check", ["true"]))
    assert not Runtime()._tools
