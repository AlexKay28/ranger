"""A checker diagnoses an invoice while the scripted worker is still running."""

import argparse
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Agent, Budget, Goal, Runtime, ScriptedBackend


def invoice(output="quiet"):
    workspace = TemporaryDirectory()
    target = Path(workspace.name) / "total"
    runtime = Runtime(budget=Budget(max_attempts=2, max_seconds=15), output=output)
    observed = asyncio.Event()

    @runtime.watch(every=0.1)
    async def checker(ctx):
        if (await ctx.gate("grep -qx 125 total")).ok:
            await ctx.tell("The draft contains the unit price. Multiply by quantity.")
            observed.set()

    async def draft(prompt):
        target.write_text("125")
        await observed.wait()
        return "Draft ready"

    async def repair(prompt):
        if "Multiply by quantity" in prompt:
            target.write_text(str(125 * 3))
        return "Rechecked"

    worker = Agent("fixture", cwd=workspace.name, backend=ScriptedBackend([draft, repair]))
    session = runtime.start(worker, Goal("Price three items at 125 cents", ["grep -qx 375 total"]))
    session.on_done(workspace.cleanup)
    return session


pipelines = {"invoice": invoice}


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", choices=("auto", "plain", "jsonl", "quiet"), default="plain")
    session = invoice(parser.parse_args().output)
    result = await session.result()
    print(f"verified={result.achieved} attempts={result.attempts}")
    if not result.achieved:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
