"""Terminal progress and summaries."""

from __future__ import annotations

import os
import sys
import threading
import time

# ---------------------------------------------------------------------- #
# live terminal UI (stderr only; auto-off outside a TTY; NO_COLOR honored)

_NO_COLOR = bool(os.environ.get("NO_COLOR"))
_RESET = "\033[0m"
_COLORS = {"cyan": "\033[36m", "green": "\033[32m", "red": "\033[31m",
           "dim": "\033[2m", "bold": "\033[1m"}


def _c(text: str, color: str) -> str:
    if _NO_COLOR:
        return text
    return f"{_COLORS.get(color, '')}{text}{_RESET if color in _COLORS else ''}"


def _clip(text: str, width: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _finish_run(spinner: object | None, label: str, started: float,
                mark: str, color: str, note: str = "") -> None:
    if spinner is None:
        return
    spinner.stop()
    mm, ss = divmod(int(time.time() - started), 60)
    note_part = f" {_c('·', 'dim')} {_clip(note, 84)}" if note else ""
    sys.stderr.write(
        f"  {_c(mark, color)} {_c(label, color)}"
        f" {_c('·', 'dim')} {_c(f'{mm:02d}:{ss:02d}', 'dim')}{note_part}\n"
    )
    sys.stderr.flush()


class _Spinner:
    """One morphing terminal line per command, opencode-wizard style.

    While running:  `⠹ search · TODO items in this… · 00:03`
    Stopped: the line is cleared so _run can print the final ✓/✗ line.
    """

    FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, label: str, preview: str) -> None:
        self._label = _c(label, "cyan")
        self._preview = _clip(preview, 40)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._spin, daemon=True)

    def _spin(self) -> None:
        start = time.time()
        i = 0
        while not self._stop.is_set():
            mm, ss = divmod(int(time.time() - start), 60)
            sys.stderr.write(
                f"\r  {_c(self.FRAMES[i % len(self.FRAMES)], 'cyan')}"
                f" {self._label} {_c('·', 'dim')} {self._preview}"
                f" {_c('·', 'dim')} {_c(f'{mm:02d}:{ss:02d}', 'dim')}   "
            )
            sys.stderr.flush()
            self._stop.wait(0.1)
            i += 1
        sys.stderr.write("\r\033[K")
        sys.stderr.flush()

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1)
