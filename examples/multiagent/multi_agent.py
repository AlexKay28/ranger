"""Multi-agent interactions: the expected patterns, ready to use.

    python multi_agent.py /path/to/target      # real agent runs, ~10 calls

Showcases the v0.6 interaction surface between two (or three) agents —
a builder and a critic, plus one debate with a judge:

  1. second_opinion — same question, two agents; disagreement is signal
  2. review         — critic judges verified facts, verdict is grammar
  3. refine_with    — do -> review -> address changes -> repeat
  4. challenge      — one agent adversarially attacks another's claim
  5. debate         — positions exchanged; an optional judge digests

All verdicts ride frozen reply contracts parsed mechanically — an
unparseable reply raises, it never guesses.
"""

import sys
from pathlib import Path

import ranger

# how much of each agent answer the terminal demo shows — the full
# text stays in the returned dicts
ANSWER_SNIPPET = 90
FINDINGS_SNIPPET = 110
DIGEST_SNIPPET = 150
# bounded refine_with rounds: do -> review -> address changes -> repeat
REFINE_MAX_ITER = 3


def demo_second_opinion(builder, critic) -> None:
    """Two answers to one question — plain comparison, no winner."""
    both = builder.second_opinion(
        critic, "in one sentence: what is in this directory?")
    print("[second_opinion] differs:", both["differs"])
    print("  builder:", both["mine"].strip()[:ANSWER_SNIPPET])
    print("  critic :", both["theirs"].strip()[:ANSWER_SNIPPET])


def demo_review(critic, builder) -> None:
    """The critic verifies the builder's latest claim itself."""
    verdict = critic.review("the state of this directory", author=builder)
    print("[review]", verdict["verdict"], "· passed:", verdict["passed"])
    print("  findings:", verdict["findings"][:FINDINGS_SNIPPET])
    if not verdict["passed"] and verdict["changes"]:
        print("  changes wanted:", verdict["changes"][:FINDINGS_SNIPPET])


def demo_refine_with(builder, critic) -> None:
    """The two-agent until: do, get reviewed, address changes, repeat."""
    outcome = builder.refine_with(
        critic,
        "create a file named AGENTS_NOTE.txt with one line: reviewed by rangers",
        max_iter=REFINE_MAX_ITER,
    )
    print("[refine_with] approved:", outcome["approved"],
          "in", outcome["iterations"], "iteration(s)")


def demo_challenge(critic, builder) -> None:
    """Adversarial: the critic attacks the builder's latest claim."""
    duel = critic.challenge(builder, rounds=1)
    print("[challenge] claim survived:", duel["survived"])
    for r in duel["rounds"]:
        print("  attack :", r["attack"][:FINDINGS_SNIPPET])
        print("  ruling :", r["ruling"])


def demo_debate(builder, critic, judge) -> None:
    """Symmetric debate over a topic, digested by a third agent."""
    round_table = ranger.debate(
        builder, critic,
        "should tiny libraries pin their dependency versions?",
        rounds=1,
        judge=judge,
    )
    print("[debate] rounds:", len(round_table["transcript"]))
    if round_table["digest"]:
        print("  judge digest:", round_table["digest"][:DIGEST_SNIPPET])


def main() -> None:
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    builder = ranger.Ranger(cwd=str(target))
    critic = ranger.Ranger(cwd=str(target))

    demo_second_opinion(builder, critic)
    demo_review(critic, builder)
    demo_refine_with(builder, critic)
    demo_challenge(critic, builder)
    demo_debate(builder, critic, ranger.Ranger(cwd=str(target)))


if __name__ == "__main__":
    main()
