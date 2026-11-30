"""Fan out independent bounded loops with par_map's loop vocabulary.

    python par_map_loops.py /path/to/project

The common real workflow (issue #20): N independent bounded loops,
gathered without hand-rolling asyncio. Each spec dispatches to that
method's async twin — `until` → `until_async()`, `resolve` →
`resolve_async()` — with one aligned result slot per spec. The per-item
contract is the twin's, unchanged: mechanical gates, honest budgets
(`budget_exhausted` is never success), and per-item failures land as
exception instances IN THEIR OWN SLOT — a red loop never cancels its
siblings. Malformed loop specs (a bad `max_iter`, say) refuse at
validation time, before a single harness is spawned.

`fix` is not in the vocabulary (no async twin); neither fits here —
compose those with a plain while-loop instead (law 6: the loop is yours).
"""

import asyncio
import sys
from pathlib import Path

import ranger


async def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: par_map_loops.py /path/to/project")
    target = Path(sys.argv[1]).resolve()
    agent = ranger.Ranger(cwd=target, timeout=300)

    parser_tests = "tests/test_parser.py"
    loops = [
        {"method": "until", "args": [
            "Make the tests in " + parser_tests + " pass. First "
            "reproduce the failure, make the smallest correct fix, and "
            "rerun only the relevant tests before reporting: "
            "python -m pytest -q " + parser_tests],
         "kwargs": {"gate_cmd": "python -m pytest -q " + parser_tests,
                    "max_iter": 2, "token_budget": 30_000}},
        {"method": "resolve", "args": ["Cover the uncovered lines of "
            "parser.py with focused tests"],
         "kwargs": {"gate_cmd": ["python -m pytest -q",
                                 "python -m pytest -q -k parser"],
                    "max_iter": 2}},
        {"method": "check", "args": ["the readme still matches setup.py"]},
    ]
    agent.costs_reset()  # bounded accounting: what THIS fan-out cost

    results = await agent.par_map(loops, max_concurrency=2)
    for i, (spec, slot) in enumerate(zip(loops, results)):
        if isinstance(slot, Exception):
            print(f"loop {i} ({spec['method']}) raised: {slot}")
            continue
        if spec["method"] == "until":
            note = (" stopped by token_budget"
                    if slot.get("budget_exhausted") else "")
            print("until achieved:", slot["achieved"],
                  "attempts:", slot["iterations"], note)
        elif spec["method"] == "resolve":
            print("resolve status:", slot["status"],
                  "iterations:", slot["iterations"])
        else:
            print("check says:", slot)
    print("cost this fan-out:", agent.costs)


if __name__ == "__main__":
    asyncio.run(main())
