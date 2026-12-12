"""Simulate ASTRA designing a reusable method for TERRA. No provider calls."""

import json

from rangers import Agent, Budget, Harness, ScriptedBackend, optimize


def invoice(quantity, price):
    expected = quantity * price

    def setup(root):
        (root / "invoice.json").write_text(json.dumps({"units": quantity, "price": price}))

    def verify(root):
        output = root / "total.txt"
        return output.is_file() and output.read_text().strip() == str(expected)

    # The worker can see the format check. The independent evaluator checks the math.
    return {"instruction": "Write the invoice total in cents to total.txt",
            "checks": ["grep -Eq '^[0-9]+$' total.txt"], "setup": setup, "verify": verify}


def worker(model, cost):
    def factory(root):
        def solve(prompt):
            data = json.loads((root / "invoice.json").read_text())
            total = data["price"]
            # This fixture deliberately models a common lighter-worker mistake.
            if model == "ASTRA" or "multiply" in prompt:
                total *= data["units"]
            (root / "total.txt").write_text(str(total))
            return "Prepared the total"

        return Agent(model, system="Use integer cents.", backend=ScriptedBackend([solve]),
                     estimated_call_usd=cost)
    return factory


def main():
    budget = Budget(max_attempts=1, max_seconds=15, max_cost=0.25, max_call_cost=0.25)
    designer = ScriptedBackend(["Read invoice.json and multiply units by price."])

    def improve(feedback):
        # The designer only sees development evidence and can propose text.
        # The host retains control of all commands, checks and budgets.
        method = designer.respond("Improve invoice processing. " + json.dumps(feedback))
        return {"guided": Harness(strategy=method, version="v2", budget=budget)}

    report = optimize(
        {"baseline": Harness(version="v1", budget=budget)},
        agents={"ASTRA": worker("ASTRA", 0.20), "TERRA": worker("TERRA", 0.02)},
        tasks={"single": invoice(1, 150), "multiple": invoice(3, 125)},
        holdout={"unseen": invoice(7, 85)}, propose=improve, min_success_rate=1.0,
    )
    for name, summary in report.development.summaries.items():
        print(f"{name}: {summary.success_rate:.0%} verified, "
              f"estimated USD per success {summary.cost_per_success:.2f}")
    print(f"Selected {report.selected.name}, holdout passed={report.passed}")


if __name__ == "__main__":
    main()
