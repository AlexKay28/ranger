"""Restore a checked event prefix without repeating a completed goal."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Harness, Ranger, ScriptedBackend, Step


def resume(pipeline, checkpoint):
    snapshot = json.loads(checkpoint.read_text(encoding="utf-8"))
    if snapshot["plan"] != pipeline.plan():
        raise ValueError("The pipeline changed")
    state = pipeline.start()
    for event in snapshot["events"]:
        state.advance(event)
    return state


def main():
    pipeline = Harness(Step("receipt", "Write a receipt", "test -s receipt.txt", 1))
    with TemporaryDirectory() as directory:
        root = Path(directory)
        workspace = root / "project"
        workspace.mkdir()
        checkpoint = root / "checkpoint.json"

        def write_receipt(prompt):
            (workspace / "receipt.txt").write_text("paid", encoding="utf-8")
            return "Receipt created"

        backend = ScriptedBackend([write_receipt])
        worker = Ranger(cwd=workspace, backend=backend)
        state = pipeline.start()
        events = []
        while (request := state.next_action()) is not None:
            if request["kind"] == "gate":
                check = worker.gate(request["command"])
                event = dict(request, code=check.code, output=check.output)
            else:
                report = worker.goal(request["instruction"], memory=False, retries=0)
                event = dict(request, report=report)
            state.advance(event)
            events.append(event)
            temporary = checkpoint.with_suffix(".tmp")
            temporary.write_text(json.dumps({"plan": pipeline.plan(), "events": events}),
                                 encoding="utf-8")
            temporary.replace(checkpoint)
            if request["kind"] == "goal":
                # Simulate restarting after the goal was durably recorded.
                state = resume(pipeline, checkpoint)
                print("Restored pending action", state.next_action()["kind"])
        print(f"Verified={state.result.achieved}, goals={len(backend.prompts)}")


if __name__ == "__main__":
    main()
