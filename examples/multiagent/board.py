"""The shared board (issue #68): opt-in cross-agent visibility.

    python board.py /path/to/target   # real agent runs, a handful of calls

Two agents attached to one plain Python `ranger.Board`: each completed
dialogue run posts its answer as a named row, and every following
dialogue run reads the board back — framed as NOT-verified claims, so
a peer's report is something to challenge, never something to trust.
Pure fact labels never read the board and never post; the board is
off unless the caller creates and attaches it.
"""

import sys
from pathlib import Path

import ranger

# how much of each answer/row the terminal demo shows — the full text
# stays on the board object
ANSWER_SNIPPET = 120
ROW_SNIPPET = 90


def main() -> None:
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()

    board = ranger.Board()
    scout = board.attach(ranger.Ranger(cwd=str(target)), name="scout")
    fixer = board.attach(ranger.Ranger(cwd=str(target)), name="fixer")

    # scout speaks; its report lands on the board, named after it
    report = scout.ask("in one sentence: what is the state of this directory?")
    print("[scout]", report.strip()[:ANSWER_SNIPPET])

    # fixer reads the board back (NOT-verified claims, budgeted rows)
    reply = fixer.do("improve one small thing scout just reported on "
                     "the board, then report what you changed")
    print("[fixer]", reply.strip()[:ANSWER_SNIPPET])

    # the caller can inspect the shared record and add notes to it
    for row in board.rows():
        print(f"[board] {row['name']} · {row['label']} · "
              f"{row['text'][:ROW_SNIPPET]}")
    board.post("caller-side note: verify with a gate next", name="ci")
    print("[board] rows now:", len(board.rows()),
          "· quote of the next read-back:",
          fixer.quote("continue working", "do")["segments"]["board"], "chars")

    # explicit wipe when the session is over — the caller owns the state
    cleared = board.clear()
    print("[board] cleared:", len(cleared))


if __name__ == "__main__":
    main()
