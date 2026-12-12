"""A scripted decision model selects a worker. A shell gate verifies the result."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Agent, Budget, Decider, Goal, Harness, ScriptedBackend


def main():
    with TemporaryDirectory() as directory:
        target = Path(directory) / "total.txt"
        target.write_text("125")
        goal = Goal("Write the total for 3 items at 125 cents each", ["grep -qx 375 total.txt"])
        method = Harness(budget=Budget(max_attempts=1, max_seconds=10))

        def repair(prompt):
            target.write_text("375")
            return "Updated the total"

        router = Decider(model="JEV", backend=ScriptedBackend(["repair"]),
                         system="Send unclear requirements to a human.", estimated_call_usd=0.001)
        decision = router.decide("How should we handle this invoice discrepancy?",
                                 ["repair", "human_review"],
                                 evidence={"units": 3, "unit_price": 125, "actual": target.read_text()})
        print("Decision", decision.choice, "estimated USD", decision.cost_usd)
        if decision.choice == "human_review":
            return
        worker = Agent("TERRA", cwd=directory, backend=ScriptedBackend([repair]),
                       estimated_call_usd=0.02)
        run = method.run(worker, goal)
        print("Verified", run.achieved, "worker estimated USD", run.cost_usd)
        if not run.achieved:
            raise RuntimeError("The invoice still failed verification")


if __name__ == "__main__":
    main()
