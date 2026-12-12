"""Drive a bounded run with a global attempt cap and inspect its trace."""

import json
from tempfile import TemporaryDirectory

from rangers import Harness, Ranger, ScriptedBackend, Step


def reserve_goal(state, credits, price):
    """Reserve a known fixed price before dispatch. A rejected request stays pending."""
    request = state.next_action()
    if not request or request["kind"] != "goal":
        raise ValueError("Expected a pending goal")
    if price > credits:
        raise RuntimeError("Insufficient credits")
    return credits - price


def main():
    pipeline = Harness(
        Step("report", "Write a report", "test -s report.md", 3),
        Step("index", "Index the report", "test -s index.md", 2),
        max_attempts=2,
        total_timeout=15,
    )
    backend = ScriptedBackend(["Working on it", "Still working"])
    with TemporaryDirectory() as root:
        result = pipeline.run(Ranger(cwd=root, backend=backend))
    trace = pipeline.trace(result, metadata={"backend": "scripted"})
    replayed = pipeline.replay_trace(json.loads(json.dumps(trace)))
    print(f"Stopped on {replayed.stop_reason} after {replayed.iterations} goals")
    # Simulate host-side billing at three credits per goal. Reuse recorded
    # observations to demonstrate when the host would stop dispatching.
    state = pipeline.start()
    credits = 5
    for event in replayed.events:
        if event["kind"] == "goal":
            try:
                credits = reserve_goal(state, credits, price=3)
            except RuntimeError:
                print(f"Paused before goal {event['attempt']} with {credits} credits left")
                break
        state.advance(event)
    if replayed.achieved or replayed.iterations != 2:
        raise RuntimeError("Expected exhaustion")


if __name__ == "__main__":
    main()
