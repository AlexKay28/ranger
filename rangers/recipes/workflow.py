"""Portable invoice workflow with two workers and a second offline session."""

from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import (Agent, AgentBundle, Budget, Goal, Harness, Job, ScriptedBackend,
                     Workflow, discover_backends)


def session(root):
    bundle = AgentBundle.load(root / "worker.json")
    invoice = Goal.load(root / "invoice.json")

    def calculate(prompt):
        assert "integer cents" in prompt
        (root / "total").write_text(str(3 * 125))
        return "Calculated the invoice"

    def publish(prompt):
        total = (root / "total").read_text()
        (root / "receipt").write_text(f"Total {total} cents")
        return "Wrote the receipt"

    writer = bundle.bind(cwd=root, backend=ScriptedBackend([calculate]))
    publisher = bundle.bind(cwd=root, backend=ScriptedBackend([publish]), model="publisher")
    method = Harness(version="invoice-v1", budget=Budget(max_attempts=1, max_seconds=10))
    workflow = Workflow(
        Job("calculate", writer, method, invoice),
        Job("publish", publisher, method,
            Goal("Write a receipt from total", ["grep -qx 'Total 375 cents' receipt"]),
            depends_on=["calculate"]),
    )
    result = workflow.run(log_path=root / "metrics.jsonl")
    print(f"achieved={result.achieved} attempts={result.attempts} estimated_usd={result.cost_usd}")
    if not result.achieved:
        raise RuntimeError(result.blocked)
    return result


def main():
    print("Adapters with reported cost support", discover_backends(require_cost=True))
    with TemporaryDirectory() as directory:
        root = Path(directory)
        AgentBundle(Agent("calculator", system="Preserve the inputs.", estimated_call_usd=0.02),
                    skills={"Currency": "Use integer cents."}).save(root / "worker.json")
        Goal("Write 3 times 125 in total", ["grep -qx 375 total"]).save(root / "invoice.json")
        session(root)
        # A fresh session checks the existing artifacts before requesting work.
        session(root)


if __name__ == "__main__":
    main()
