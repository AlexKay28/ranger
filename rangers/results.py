"""Public operation results and execution errors."""

from __future__ import annotations


class Result(dict):
    """A dict whose keys are also readable as attributes."""

    def __getattr__(self, name: str):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None

    def __bool__(self) -> bool:
        """A failed loop, harness or review must never pass an if statement."""
        for key in ("achieved", "passed"):
            if key in self:
                return self[key] is True
        return len(self) > 0


class RangerError(RuntimeError):
    """Raised when a Ranger operation fails."""


class RangerTimeout(RangerError):
    """Raised when a harness operation exceeds its timeout."""


class RangerHarnessError(RangerError):
    """Raised when the harness CLI is unavailable or fails unexpectedly."""


class RangerProtocolError(RangerHarnessError):
    """The backend or model violated its response contract."""


class _GateResult:
    """The mechanically verified result of a shell gate."""

    def __init__(self, code: int | None, output: str):
        self.ok = code == 0
        self.code = code
        self.output = output[-4000:]

    def __bool__(self) -> bool:
        return self.ok

    def __repr__(self) -> str:
        return (f"_GateResult(ok={self.ok!r}, code={self.code!r}, "
                f"output={self.output!r})")
