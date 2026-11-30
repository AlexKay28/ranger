"""Opt-in shared board (issue #68, phase 1): cross-agent visibility.

`ranger.Board` is the FULL-TEXT read-back channel between agents the
caller explicitly attaches to it — the complement of the run_log (the
digest-only audit trail for the CALLER's tools): a board is read back
INTO composed prompts, so attached agents can see each other's
completed reports without any runtime, scheduler or discovery. No
agent ever sees a board unless the caller created it and attached the
agent (law 4: state is explicit, Python-side).

Two seams, one object (law 5):

- WRITE — the run-completion seam (where run_log fires): every
  COMPLETED run of an eligible dialogue label (`ask`/`do`/`edit`/
  `write`) appends ONE row `{name, ts, label, text}`. Errored and
  interrupted runs never post (law 3: nothing is claimed), and pure
  fact labels never post or read (`_PURE_LABELS`, the memory/recall
  system's own purity source — reused, never forked: a verdict must
  not be a function of peer chat, law 4's corollary). The async twin
  posts through the same completion seam.
- READ — `_compose_prompt`: latest-first rows within `board_budget`
  chars, oldest dropped WHOLE (never a partial row), framed with the
  debate's battle-tested NOT-verified header so peer reports enter as
  claims to challenge, never as facts. The block's position sits
  between the grants block and the recall block; with `board=None`
  (the default) the block is "" and composed prompts stay
  byte-identical to a no-board run.

Concurrency nondeterminism is documented, not solved: with several
attached agents composing concurrently, the block reflects the board
at compose time — read-your-writes is never promised. The board is
NOT a fact store (peer prose is claims), NOT durable (plain list,
`clear()` wipes) and deliberately socket/IPC-free.
"""
from __future__ import annotations

from ._contracts import _PURE_LABELS
from ._runlog import utc_now_iso

#: dialogue labels whose COMPLETED runs post one row each. The pure
#: fact labels NEVER post — the exclusion comes from the one purity
#: source the memory/recall system already uses (`_contracts
#: ._PURE_LABELS`), and pure labels can never appear here; loop rounds
#: ride `ask`/`do`, so every completed round posts exactly like a
#: direct call (the async twin shares the completion seam).
BOARD_LABELS = frozenset({"ask", "do", "edit", "write"}) - _PURE_LABELS

#: the label a caller-side manual note posts under
NOTE_LABEL = "note"

#: rendered per-row budget overhead: the "\n\n" separator rides every
#: selected row the same way RECALL_MSG_OVERHEAD rides every message
ROW_OVERHEAD = 2

#: the NOT-verified framing, verbatim from the battle-tested debate
#: header (_debate._position_prompt) — peer reports enter the prompt
#: as claims to challenge, never as established facts
BOARD_HEADER = (
    "## Shared board — recent reports from attached agents "
    "(NOT verified — challenge it with facts if it is wrong)"
)


class Board:
    """Opt-in cross-agent visibility: a plain, visible list of rows.

    Created by the caller, populated at the run-completion seam and
    (optionally) manually via `post()`, read back into composed
    prompts of attached agents and inspectable any time via `rows()`.
    No runtime, no threads, no auto-discovery: an agent sees the
    board ONLY when the caller attached it, and the board is the ONLY
    thing `attach()` shares — the clone keeps fresh `context` and
    `_costs` containers (the issue-#21 lesson, made a feature).

        board = ranger.Board()
        scout = board.attach(ranger.Ranger(cwd="repo"), name="scout")
        fixer = board.attach(ranger.Ranger(cwd="repo"), name="fixer")
        fixer.do("reproduce the failure scout reported on the board")
        board.rows()                    # read-only, latest-first
        board.post("caller-side note", name="ci")
        board.clear()                  # explicit wipe, returns the rows
    """

    def __init__(self) -> None:
        self._rows: "list[dict]" = []
        self._names: "set" = set()

    def __repr__(self) -> str:
        return (f"Board(rows={len(self._rows)}, "
                f"attached={sorted(self._names)!r})")

    @staticmethod
    def _check_name(name) -> str:
        """Validate one board name: non-empty str, returned stripped."""
        if not isinstance(name, str) or not name.strip():
            raise ValueError(
                f"board name must be a non-empty str, got {name!r}")
        return name.strip()

    def attach(self, agent, name: str) -> "Ranger":
        """Attach an agent: sugar for `agent.with_config(board=self,
        board_name=name)`.

        The returned clone SHARES this board object and NOTHING else
        mutable — context, costs ledger and the snapshot registry are
        fresh containers from birth (issue #21). A duplicate `name`
        on this board refuses before any run can spawn under it; a
        non-Ranger agent refuses with TypeError.
        """
        if not hasattr(agent, "with_config"):
            raise TypeError("attach() needs a Ranger (a with_config-"
                            "capable agent), got {!r}".format(agent))
        name = self._check_name(name)
        if name in self._names:
            raise ValueError(
                f"name {name!r} is already attached to this board — "
                f"a row's name must identify exactly one agent")
        self._names.add(name)
        return agent.with_config(board=self, board_name=name)

    def post(self, text: str, name: str = "caller",
             label: str = NOTE_LABEL) -> dict:
        """Append ONE row `{name, ts, label, text}`; returns a copy.

        The completion seam posts answers here under the agent's
        attached name; the caller may post manual notes under any
        name (default `"caller"`; label `"note"`).
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError(
                f"board.post() needs non-empty text, got {text!r}")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(
                f"board.post() label must be a non-empty str, got {label!r}")
        row = {"name": self._check_name(name), "ts": utc_now_iso(),
               "label": label.strip(), "text": text}
        self._rows.append(row)
        return dict(row)

    def rows(self) -> "list[dict]":
        """All rows, LATEST-FIRST, as fresh dicts (read-only view)."""
        return [dict(r) for r in reversed(self._rows)]

    def clear(self) -> "list[dict]":
        """Wipe the board; returns what was cleared (latest-first)."""
        cleared = self.rows()
        self._rows.clear()
        return cleared


def _row_text(row: dict) -> str:
    """One rendered row: attribution header line, then the full text."""
    return (f"[{row['name']} · {row['label']} · {row['ts']}]\n"
            + row["text"])


def _board_policy_problem(board, board_name) -> "str | None":
    """The refusal message for a bad board/board_name pair (None = ok).

    Pure lookup, never raises: `validate_board` owns the one raise,
    so the seam keeps a single trust-boundary guard. A `board_name`
    without a `board` is a typo (a name alone labels nothing); a
    board without a name refuses too — a row must be attributable, or
    the read-back block would mix everyone into one voice.
    """
    if board is None:
        if board_name is not None:
            return ("board_name is set without board= — pass both "
                    "(attach() or with_config(board=..., board_name=...)), "
                    f"got board_name={board_name!r}")
        return None
    if not isinstance(board, Board):
        return f"board must be a ranger.Board or None, got {board!r}"
    if not isinstance(board_name, str) or not board_name.strip():
        return ("board_name must be a non-empty str when board is set, "
                f"got {board_name!r}")
    return None


def validate_board(board, board_name) -> None:
    """board: None (off) or a `Board`, with a non-empty str
    `board_name` riding along when set.

    The issue-#68 shared-board policy, validated with the same seam
    discipline as the child_limits/capacity_check family: per-call,
    with_config (what `Board.attach` itself is sugar for) and the
    class default all flow through ONE check at `_validate_ov` that
    refuses BEFORE any snapshot or spawn, and one raise here.
    """
    problem = _board_policy_problem(board, board_name)
    if problem is not None:
        raise ValueError(problem)


def validate_board_budget(board_budget) -> None:
    """board_budget: a positive int (chars) — the read-back block's
    cap, validated exactly like `skills_budget` (the established
    positive-int budget pattern). The class default comes from
    `_contracts._BOARD_BUDGET`; 0/negative/bool/non-int refuse at
    the shared seam, before any snapshot or spawn.
    """
    if (not isinstance(board_budget, int) or isinstance(board_budget, bool)
            or board_budget < 1):
        raise ValueError(
            f"board_budget must be a positive int, got {board_budget!r}")


def board_block(board: "Board", budget: int) -> str:
    """The board read-back block ('' when nothing fits the budget).

    LATEST-FIRST within `budget` chars, oldest rows dropped WHOLE —
    the same clean-cut walk the recall block uses (never a partial,
    garbled row). The fixed NOT-verified header frames every selected
    row; the budget governs the row bodies plus their separators, not
    the header. The empty board renders as "" — no placeholder noise.
    """
    selected: "list[dict]" = []
    total = 0
    for row in board.rows():          # latest-first
        total += len(_row_text(row)) + ROW_OVERHEAD
        if total > budget:
            break
        selected.append(row)
    if not selected:
        return ""
    body = "\n\n".join(_row_text(r) for r in selected)
    return BOARD_HEADER + "\n" + body + "\n\n"


def post_completed_run(o: dict, label: str, answer: str) -> None:
    """The board's WRITE half — called at the run-completion seam.

    One row per COMPLETED run whose label is a recall-eligible
    dialogue label (`ask`/`do`/`edit`/`write`); pure fact labels and
    errored/interrupted runs never reach here. Both transports land
    on the same completion seam, so the async twin posts identically.
    """
    board = o.get("board")
    if board is None or label not in BOARD_LABELS:
        return
    board.post(answer, name=o.get("board_name") or "caller",
               label=label)
