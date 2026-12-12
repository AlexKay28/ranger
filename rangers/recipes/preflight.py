"""Compare two deployment configurations without starting a CLI or running checks."""

from rangers import Agent, Budget, Goal, Harness


def main():
    task = Goal("Fix the invoice parser", checks=["python -m unittest"])
    method = Harness(version="invoice-v1", budget=Budget(
        max_attempts=2, max_cost=0.10, max_call_cost=0.05,
    ))
    # Fictional worker names and illustrative prices.
    workers = [
        Agent("ASTRA", backend="codex", effort="low", estimated_call_usd=0.20),
        Agent("TERRA", backend="opencode", effort="low", estimated_call_usd=0.02),
    ]
    for worker in workers:
        report = method.preflight(worker, task)
        print(worker.model, report["plan_hash"][:12])
        print("  effort delivery", report["effort_delivery"])
        print("  cost sources in order", report["cost_priority"])
        print("  USD reserved per call", report["reservation_usd"])
        print("  first call blocked by", report["first_call_blocked_by"])


if __name__ == "__main__":
    main()
