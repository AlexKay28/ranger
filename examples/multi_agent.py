"""Plain-Python multi-agent recipes built from ask() and review().

    python multi_agent.py /path/to/target
"""

import sys
from pathlib import Path

import rangers


def second_opinion(first, second, prompt):
    """Ask two agents the same question; disagreement is the signal."""
    mine, theirs = first.ask(prompt), second.ask(prompt)
    normalize = lambda text: " ".join(text.split()).casefold()
    return {"mine": mine, "theirs": theirs, "differs": normalize(mine) != normalize(theirs)}


def challenge(reviewer, author, subject):
    """Use a verified review as a simple challenge to an author's claim."""
    return reviewer.review(subject, author=author)


def debate(first, second, topic):
    """Exchange positions on a topic; callers can add rounds or a judge."""
    first_position = first.ask(f"State your position on: {topic}")
    second_position = second.ask(
        f"State your position on: {topic}\n\nOther position:\n{first_position}"
    )
    return {"first": first_position, "second": second_position}


def main() -> None:
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    builder = rangers.Ranger(cwd=str(target))
    critic = rangers.Ranger(cwd=str(target))

    both = second_opinion(builder, critic, "In one sentence: what is in this directory?")
    print("[second opinion] differs:", both["differs"])

    verdict = critic.review("the state of this directory", author=builder)
    print("[review]", verdict["verdict"])

    goal = "create a file named AGENTS_NOTE.txt with one line: reviewed by rangers"
    task = goal
    for _ in range(3):
        report = builder.do(task)
        verdict = critic.review(goal, author=report)
        if verdict.passed:
            break
        task = f"{goal}\n\nAddress the review:\n{verdict.changes}"
    print("[bounded review] approved:", verdict.passed)

    challenge_result = challenge(critic, builder, "the state of this directory")
    print("[challenge recipe]", challenge_result["verdict"])

    positions = debate(builder, critic, "should tiny libraries pin dependency versions?")
    print("[debate recipe]", positions["first"][:90])


if __name__ == "__main__":
    main()
