"""Offline onboarding tools for the programmable API."""

import json
import platform
import shutil
import sys
from importlib.resources import files

from . import __version__, discover_backends
from .demo import run_repair

RECIPES = {
    "supervised": "Watch a checker diagnose a live worker and queue feedback for repair.",
    "live": "Watch a two-worker graph recover from a failed check in a terminal.",
    "decider": "Route a failed check to a worker using a separate decision model.",
    "workflow": "Save a goal and agent bundle, then run dependent workers twice.",
    "preflight": "Compare cost admission and effort settings before switching workers.",
    "demo": "Repair a wrong answer under an attempt limit.",
    "regression_guard": "Catch a later change that breaks a passing step.",
    "harness_transfer": "Compare ASTRA and TERRA on held-out work with synthetic prices.",
}


def source(name):
    package = "rangers" if name == "demo" else "rangers.recipes"
    return files(package).joinpath(name + ".py").read_text(encoding="utf-8")


def show(data, as_json):
    if as_json:
        print(json.dumps(data))
    else:
        for key, value in data.items():
            print(f"{key} = {value}")


def doctor(args):
    adapters = discover_backends()
    tools = {name: adapters[name]["available"] for name in ("codex", "opencode")}
    tools["grep"] = shutil.which("grep") is not None
    missing = [name for name in ("grep", args.backend) if name and not tools[name]]
    show(dict(version=__version__, python=platform.python_version(), **tools,
              adapters=adapters, missing_required=missing, ok=not missing, authentication="unchecked"), args.json)
    return int(bool(missing))


def skill_files(entry="SKILL.md"):
    package = files("rangers")
    guides = {f"references/{item.name}": item.read_text(encoding="utf-8")
              for item in package.joinpath("references").iterdir() if item.name.endswith(".md")}
    guides[entry] = package.joinpath("SKILL.md").read_text(encoding="utf-8")
    return guides


def init(root):
    content = {
        "main.py": source("demo"),
        **skill_files("AGENTS.md"),
        "requirements.txt": f"rangers=={__version__}\n",
        ".gitignore": "__pycache__/\ntrace*.json\n",
        "README.md": """# Verified repair

Use the Python environment that created this project. Run `python main.py`
and `python -m unittest -v`. Both run offline and require grep.
Change the goal, its acceptance command and both fixture responses together.
Keep the failing case when switching to a live agent. Only use trusted commands.

To inspect a run, execute
`python -c "from main import main, Path; main(Path('trace.json'))"`
then `python -m rangers explain trace.json`. Use a fresh filename for each
run and keep traces private. They may contain prompts and file contents.
""",
        "test_main.py": """import unittest

from main import run_repair


class RepairTest(unittest.TestCase):
    def test_recovery(self):
        run = run_repair()
        self.assertTrue(run.achieved)
        self.assertEqual(run.attempts, 2)

    def test_exhaustion(self):
        self.assertFalse(run_repair(max_attempts=1).achieved)
""",
    }
    root.mkdir(parents=True, exist_ok=False)
    for name, text in content.items():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    print(f"Created {root}. Run python main.py and python -m unittest -v inside it.")


QUESTIONS = {
    "accepted": "The worker writes 41 then 42. The gate requires 42. With max_attempts=1, is achieved true or false?",
    "attempts": "With max_attempts=2, how many worker attempts are used?",
    "gates": "Including the initial and final checks, how many gates run with max_attempts=2?",
}


def learn(args):
    if args.answers is None:
        if args.json or not sys.stdin.isatty():
            show(QUESTIONS, args.json)
            return
        answers = {key: input(question + " ") for key, question in QUESTIONS.items()}
    else:
        answers = json.loads(args.answers)
        if not isinstance(answers, dict) or answers.keys() != QUESTIONS.keys():
            raise ValueError("Provide answers for " + ", ".join(QUESTIONS))
    limited, full = run_repair(1), run_repair(2)
    expected = dict(accepted=limited.achieved, attempts=full.attempts, gates=full.metrics.gate_calls)
    hints = dict(accepted="Check the file after the first draft.",
                 attempts="Count worker calls only.",
                 gates="Run the demo and count the lines with exit codes.")
    wrong = {k: hints[k] for k, v in expected.items()
             if str(answers[k]).strip().lower() != str(v).lower()}
    show(dict(passed=not wrong, hints=wrong), args.json)
    return int(bool(wrong))
