# Working with Ranger

Check the Python import before choosing an example. This repository ships
two independent APIs in one distribution.

- `import rangers` uses programmable agents, command gates, telemetry and
  evaluation. Read [rangers/SKILL.md](rangers/SKILL.md). Run
  `python3 -m rangers demo` offline and `python3 -m rangers api --json`
  to inspect this checkout's signatures.
- `import ranger` uses callable steps, async workflows, safety rails and run
  logs. Read [docs/CALLABLE.md](docs/CALLABLE.md) and [docs/API.md](docs/API.md).

Run `python3 -m pytest -q` for the offline suite. When adding tests, update
the collected count in `docs/ARCHITECTURE.md` from
`python3 -m pytest --collect-only -q`.
