"""Optional stdio bridge for trusted, host-defined pipeline factories."""

import asyncio
from dataclasses import asdict
from importlib import import_module

from .runtime import Session


def create_server(pipelines, sessions):
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("rangers")

    def get(run_id):
        if run_id not in sessions:
            raise ValueError("Unknown session")
        return sessions[run_id]

    def snapshot(session):
        return {
            "run_id": session.id,
            "status": session.status,
            "step": session.step,
            "cursor": len(session._events),
        }

    @server.tool(name="rangers.start")
    async def start(pipeline: str) -> dict[str, object]:
        """Launch a named pipeline. No commands, paths or model overrides are accepted."""
        if pipeline not in pipelines:
            raise ValueError("Unknown pipeline")
        if len(sessions) >= 100:
            completed = next((key for key, s in sessions.items() if s._task.done()), None)
            if completed is None:
                raise ValueError("Session capacity reached")
            del sessions[completed]
        session = pipelines[pipeline]()
        if not isinstance(session, Session):
            raise TypeError("Factory must return Runtime.start(...)")
        sessions[session.id] = session
        # A parent may never poll a failed session. Retrieve its exception on exit.
        session._task.add_done_callback(lambda task: None if task.cancelled() else task.exception())
        return snapshot(session)

    @server.tool(name="rangers.status")
    async def status(run_id: str) -> dict[str, object]:
        """Read the current step, state and latest event cursor."""
        return snapshot(get(run_id))

    @server.tool(name="rangers.events")
    async def events(run_id: str, after: int = 0) -> dict[str, object]:
        """Read up to 100 events after a sequence number."""
        batch = get(run_id).events(after)[:100]
        return {"events": [asdict(e) for e in batch], "cursor": batch[-1].seq if batch else after}

    @server.tool(name="rangers.tell")
    async def tell(run_id: str, message: str) -> dict[str, object]:
        """Provide evidence. Check whether it was delivered or queued."""
        return {"delivery": await get(run_id).tell(message)}

    @server.tool(name="rangers.pause")
    async def pause(run_id: str) -> dict[str, object]:
        """Pause at the next checkpoint. Deadlines keep running."""
        session = get(run_id)
        session.pause()
        return snapshot(session)

    @server.tool(name="rangers.resume")
    async def resume(run_id: str) -> dict[str, object]:
        """Resume a paused session."""
        session = get(run_id)
        session.resume()
        return snapshot(session)

    @server.tool(name="rangers.stop")
    async def stop(run_id: str) -> dict[str, object]:
        """Cancel a session and wait for cleanup."""
        session = get(run_id)
        await session.cancel()
        return snapshot(session)

    @server.tool(name="rangers.result")
    async def result(run_id: str) -> dict[str, object]:
        """Poll for a verified result without returning prompts, output or trace contents."""
        session = get(run_id)
        summary = snapshot(session)
        if session._task.done() and not session._task.cancelled():
            error = session._task.exception()
            if error is not None:
                summary.update(error=type(error).__name__, achieved=False)
            else:
                run = await session.result()
                summary.update(
                    achieved=run.achieved,
                    failed_step=run.failed_step,
                    stop_reason=run.get("stop_reason"),
                    cost_usd=run.cost_usd,
                    cost_source=run.metrics.cost_source,
                    tokens=run.tokens,
                    attempts=run.attempts,
                    duration=run.duration,
                )
        return summary

    @server.tool(name="rangers.pipelines")
    async def names() -> dict[str, object]:
        """List names allowed by the local server configuration."""
        return {"pipelines": sorted(pipelines)}

    return server


async def serve(entry):
    module, sep, name = entry.partition(":")
    if not sep or not name.isidentifier():
        raise ValueError("Expected an installed module:registry")
    try:
        import mcp.server.fastmcp  # noqa: F401
    except ImportError:
        raise ValueError("Install 'rangers[mcp]' on Python 3.10+ to use the bridge") from None
    pipelines = getattr(import_module(module), name)
    if (
        not isinstance(pipelines, dict)
        or not pipelines
        or not all(isinstance(k, str) and k and callable(v) for k, v in pipelines.items())
    ):
        raise ValueError("Expected a mapping of names to session factories")
    sessions = {}
    server = create_server(dict(pipelines), sessions)
    try:
        await server.run_stdio_async()
    finally:
        await asyncio.gather(*(s.cancel() for s in sessions.values()), return_exceptions=True)
