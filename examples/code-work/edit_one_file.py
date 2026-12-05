"""Make one bounded edit to an existing file.

    python edit_one_file.py /path/to/project src/parser.py "Handle empty input"
"""

import sys
from pathlib import Path

import ranger

# the demo's shape: exactly project + file + instruction
EXPECTED_ARGC = 4
RUN_TIMEOUT_S = 180      # per agent run


def main() -> None:
    if len(sys.argv) != EXPECTED_ARGC:
        raise SystemExit("usage: edit_one_file.py PROJECT FILE INSTRUCTION")
    project, file, instruction = sys.argv[1:EXPECTED_ARGC]
    agent = ranger.Ranger(cwd=Path(project), timeout=RUN_TIMEOUT_S)
    print(agent.edit(file, instruction))


if __name__ == "__main__":
    main()
