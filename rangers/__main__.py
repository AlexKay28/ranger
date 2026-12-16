"""Discover the installed programmable API without starting a model."""

import argparse
import inspect
import json
from pathlib import Path

import rangers
from . import _guide
from ._explain import explain


def _entries():
    for name in sorted(rangers.__all__):
        obj = getattr(rangers, name)
        if not callable(obj) or (inspect.isclass(obj) and issubclass(obj, (Exception, dict))):
            continue
        yield name, obj
        if inspect.isclass(obj):
            for method, fn in inspect.getmembers(obj, inspect.isroutine):
                if not method.startswith("_"):
                    yield f"{name}.{method}", fn


def _api(args, parser):
    entries = dict(_entries())
    if args.name:
        if args.name not in entries:
            parser.error(f"unknown entry {args.name!r}. Run 'python -m rangers api' to list names")
        entries = {args.name: entries[args.name]}
    signatures = {name: str(inspect.signature(obj)) for name, obj in entries.items()}
    if args.json:
        print(json.dumps({"version": rangers.__version__, "signatures": signatures}))
    else:
        print("rangers", rangers.__version__)
        for name, signature in signatures.items():
            print(name + signature)
        if args.name:
            print(inspect.getdoc(entries[args.name]) or "")


def _skill(args, parser):
    content = _guide.skill_files()
    if args.install is None:
        key = f"references/{args.topic}.md" if args.topic else "SKILL.md"
        if key not in content:
            parser.error("Unknown topic. Choose from " + ", ".join(
                Path(name).stem for name in content if name.startswith("references/")))
        print(content[key], end="")
        return
    root = args.install / "rangers"
    pending = {}
    for name, text in content.items():
        target = root / name
        if target.exists():
            if target.read_text(encoding="utf-8") != text:
                parser.error(f"{target} already exists with different instructions. Compare before updating.")
        else:
            pending[target] = text
    for target, text in pending.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("x", encoding="utf-8") as handle:
            handle.write(text)
    print(root / "SKILL.md")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    mcp = commands.add_parser("mcp", help="Serve trusted session factories over stdio")
    mcp.add_argument("registry", metavar="MODULE:NAME", help="Installed Python registry dictionary")
    skill = commands.add_parser("skill", help="Print or explicitly install the bundled SKILL.md")
    mode = skill.add_mutually_exclusive_group()
    mode.add_argument("--topic", help="Print one reference guide by filename without .md")
    mode.add_argument("--install", type=Path, metavar="SKILLS_DIR",
                       help="Install the skill and reference guides without overwriting edits")
    api = commands.add_parser("api", help="Inspect installed public call signatures")
    api.add_argument("name", nargs="?", help="For example Harness.run or evaluate")
    api.add_argument("--json", action="store_true", help="Return machine-readable signatures")
    demo = commands.add_parser("demo", help="Run an offline repair in a temporary directory")
    mode = demo.add_mutually_exclusive_group()
    mode.add_argument("--trace", type=Path, help="Write a trace to a new file")
    mode.add_argument("--live", action="store_true", help="Watch an offline workflow retry and verify")
    mode.add_argument("--source", action="store_true", help="Print runnable Python instead")
    doctor = commands.add_parser("doctor", help="Check offline tools and optional backend executables")
    doctor.add_argument("--backend", choices=["codex", "opencode"])
    init = commands.add_parser("init", help="Create an offline starter project in a new directory")
    init.add_argument("path", type=Path)
    examples = commands.add_parser("examples", help="List recipes or print runnable source by name")
    examples.add_argument("name", nargs="?", choices=list(_guide.RECIPES))
    report = commands.add_parser("explain", help="Inspect a trace or the last run in a metrics log")
    report.add_argument("path", type=Path)
    learn = commands.add_parser("learn", help="Predict the results of offline runs")
    learn.add_argument("--answers", help="Grade a JSON object keyed by exercise name")
    for command in (doctor, examples, report, learn):
        command.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        return _dispatch(args, parser)
    except (OSError, ValueError, EOFError) as error:
        parser.error(str(error))


def _dispatch(args, parser):
    if args.command == "mcp":
        import asyncio
        from ._mcp import serve
        return asyncio.run(serve(args.registry))
    if args.command == "doctor":
        return _guide.doctor(args)
    if args.command == "init":
        return _guide.init(args.path)
    if args.command == "learn":
        return _guide.learn(args)
    if args.command == "examples":
        if args.name:
            source = _guide.source(args.name)
            if args.json:
                _guide.show(dict(name=args.name, source=source), True)
            else:
                print(source, end="")
        else:
            _guide.show(_guide.RECIPES, args.json)
    elif args.command == "explain":
        try:
            _guide.show(explain(args.path), args.json)
        except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as error:
            parser.error(f"Invalid run evidence ({error})")
    elif args.command == "skill":
        _skill(args, parser)
    elif args.command == "api":
        _api(args, parser)
    elif args.command == "demo":
        if args.live:
            from .recipes.live import main as run_live
            return run_live()
        if args.source:
            print(_guide.source("demo"), end="")
        else:
            from .demo import main as run_demo
            run_demo(args.trace)
    else:
        parser.print_help()


if __name__ == "__main__":
    raise SystemExit(main())
