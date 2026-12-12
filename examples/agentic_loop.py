"""A small Python-owned agentic loop.

Run from the project you want to improve:

    python agentic_loop.py "tidy this repository" 2
"""

import sys

from rangers import ask, do, search


def main() -> None:
    goal = sys.argv[1] if len(sys.argv) > 1 else "tidy this repository"
    passes = int(sys.argv[2]) if len(sys.argv) > 2 else 2

    for _ in range(passes):
        findings = search(f"small rough edges relevant to: {goal}")
        step = ask(f"Goal: {goal}\n\nFindings:\n{findings}\n\nPick one small next step.")
        print(do(step))


if __name__ == "__main__":
    main()
