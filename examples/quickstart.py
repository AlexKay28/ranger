"""A tiny ranger script. Run it from the project you want to improve."""

from rangers import ask, do, gate, search, summarize, write


def main() -> None:
    print(search("find one small, useful improvement"))
    do(ask("pick the smallest useful improvement and describe it in one sentence"))
    notes = write("summarize this project in three short bullets", "RANGER_NOTES.md")
    print(summarize(notes))

    while not (tests := gate("python3 -m pytest -q")):
        do(f"make the failing tests pass:\n{tests.output}")


if __name__ == "__main__":
    main()
