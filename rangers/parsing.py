"""Decision parsing for model-generated verdicts."""

import re

from .results import RangerError, RangerProtocolError


def parse_verdict(answer: str, strict: bool) -> bool:
    lines = answer.strip().splitlines()
    if strict:
        if len(lines) not in (1, 2) or lines[0].strip().upper() not in ("YES", "NO"):
            raise RangerProtocolError("check() expected a standalone YES/NO first line")
        if len(lines) == 2 and re.match(r"(?i)^\s*(yes|no)(?:\s*$|[.,:—–-])", lines[1]):
            raise RangerProtocolError("check() got a second YES/NO verdict")
        if len(lines) == 2 and re.search(
            r"(?i)\b(cannot|can'?t|unable to|could not) (verify|confirm|determine)\b", lines[1]
        ):
            raise RangerProtocolError("check() evidence disclaims verification")
        return lines[0].strip().upper() == "YES"

    return _legacy_verdict(answer, lines)


def _legacy_verdict(answer, lines):
    def standalone(line: str):
        m = re.fullmatch(r"\W*(yes|no)\W*", line.strip(), re.IGNORECASE)
        return m.group(1).upper() if m else None
    # An admission on the first line invalidates even a later verdict.
    if lines and re.search(
        r"\b(cannot|can'?t|couldn'?t|unable|unknown|unsure|not sure|no idea)\b",
        lines[0], re.IGNORECASE,
    ):
        raise RangerError(
            "check() got an unconfident non-verdict from:\n" + answer[:300]
        )
    # Accept a leading verdict with evidence and standalone verdict lines
    # after preamble. Also detect later verdicts followed by punctuation
    # and evidence, without treating ordinary prose as a verdict.
    verdicts = [v for v in (standalone(line) for line in lines) if v]
    match = re.match(r"\W*(yes|no)\b", lines[0], re.IGNORECASE) if lines else None
    if match and not standalone(lines[0]):
        verdicts.insert(0, match.group(1).upper())
    for line in lines[1:]:
        if not standalone(line):
            match = re.match(r"\W*(yes|no)\s*[,:—–-]", line.strip(), re.IGNORECASE)
            if match:
                verdicts.append(match.group(1).upper())
    if len(set(verdicts)) > 1:
        raise RangerError(
            "check() got contradictory YES and NO verdicts from:\n" + answer[:300]
        )
    if verdicts:
        return verdicts[0] == "YES"
    raise RangerError(
        f"check() could not parse a YES/NO verdict from:\n{answer[:300]}"
    )
