"""Validate the schema and source evidence before publishing extracted data."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from rangers import Ranger, RangerError, ScriptedBackend


def main():
    source = "Ticket T-42 was assigned to Ada."
    with TemporaryDirectory() as directory:
        target = Path(directory) / "ticket.json"

        def valid(candidate):
            try:
                ticket = json.loads(candidate.read_text(encoding="utf-8"))
            except ValueError:
                return False
            return (isinstance(ticket, dict) and set(ticket) == {"id", "owner"}
                    and all(type(value) is str and value for value in ticket.values())
                    and f"Ticket {ticket['id']} was assigned to {ticket['owner']}." == source)

        def draft(owner):
            def respond(prompt):
                path = Path(prompt.split("at exactly: ")[-1].splitlines()[0])
                path.write_text(json.dumps({"id": "T-42", "owner": owner}), encoding="utf-8")
                return str(path)
            return respond

        worker = Ranger(cwd=directory, memory=False,
                        backend=ScriptedBackend([draft("Alice"), draft("Ada")]))
        for attempt in range(2):
            try:
                worker.write(f"Extract id and owner as JSON from {source}", target, validate=valid)
            except RangerError:
                if attempt:
                    raise
                print("Rejected unsupported owner")
            else:
                print(target.read_text(encoding="utf-8"))
                break


if __name__ == "__main__":
    main()
