"""Work in a project ontology (SKILL.md): resolve, compile, quote — 0 calls.

    python ontology_gate.py        # offline demo: no model, no login

The workflow when a target project ships a term registry / ontology
(a vocabulary file): treat it as the RESOLUTION SOURCE for the goal's
words, the same way the repo's tests resolve "done".

  1. RESOLVE — every domain term in the goal is looked up against the
     registry BEFORE any prompt is composed; an unknown term is an
     honest stop, never an improvised synonym;
  2. COMPILE — a competency question ("which services depend on the
     payments gateway?") is compiled into a `gate_cmd` / shell command
     that answers it MECHANICALLY — grep and exit codes, not a model's
     feeling that it was "answered";
  3. QUOTE — the registry rides along on runs via the `skills=` option;
     `quote()` prices the next run with and without it BEFORE paying,
     and `agent.costs` proves this script made zero agent calls.

The project here is a throwaway directory built in a tempdir; swap in
your own registry file and grep vocabulary and the same three steps
run unchanged.
"""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import ranger

# the project's ontology, one line per term — exactly the row shape of
# this repo's own ONTOLOGY.md: meaning | where it lives
REGISTRY_LINES = {
    "payments gateway": "billing entry point: services/payments.py",
    "subscription": "recurring plan charge: services/subscription.py",
    "notify": "user notification sender: services/notify.py",
    "checkout": "shopping-cart close: services/checkout.py",
}

# the competency question and the goal composed ONLY from its terms
QUESTION = "which services depend on the payments gateway?"
GOAL_TERMS = ["payments gateway", "subscription", "checkout"]

# the registry file the AGENT would see verbatim via skills= (never a
# hand-pasted copy in every prompt)
REGISTRY_NAME = "ONTOLOGY.md"


def seed_project(root: Path) -> Path:
    """Build the throwaway project: four services + the registry file."""
    services = root / "services"
    services.mkdir()
    bodies = {
        "payments.py": "def charge(): ...\n",
        "subscription.py": "from services.payments import charge\n",
        "checkout.py": "from services.payments import charge\n",
        "notify.py": "def notify_user(): ...\n",
    }
    for name, body in bodies.items():
        (services / name).write_text(body)
    lines = [f"| {term} | {where} |"
             for term, where in REGISTRY_LINES.items()]
    registry = root / REGISTRY_NAME
    registry.write_text("# project ontology\n\n| Term | Where it lives |\n|---|---|\n"
                        + "\n".join(lines) + "\n")
    return registry


def resolve(goal_terms: list) -> list:
    """Step 1: resolve every goal term against the registry, honestly.

    An unknown term is a REFUSAL naming it — compose prompts only from
    the registry's exact terms, never improvised synonyms."""
    for term in goal_terms:
        if term not in REGISTRY_LINES:
            sys.exit(f"UNRESOLVED TERM {term!r}: not in the project "
                     "registry — add it there or reword the goal; do "
                     "not improvise a synonym")
    print("[resolve] all goal terms known to the registry:")
    for term in goal_terms:
        print(f"    {term} -> {REGISTRY_LINES[term]}")


def compile_gate(root: Path) -> str:
    """Step 2: compile the competency question into a mechanical answer.

    `grep -l` lists the services that name the payments gateway — file
    names and exit codes, no model opinion involved."""
    return (r"grep -rl 'services\.payments' "
            f"{root / 'services'} | sort")


def print_quote_comparison(agent: ranger.Ranger, registry: Path) -> None:
    """Step 3: price the registry BEFORE paying for it on real runs.

    `quote()` composes prompts and measures them — it never spawns, so
    this costs zero tokens."""
    bare = agent.quote("improve one service's error handling", label="do")
    with_registry = agent.quote("improve one service's error handling",
                                label="do", skills=[str(registry)])
    delta_chars = (with_registry["chars_total"]
                   - bare["chars_total"])
    print(f"[quote] next run: {bare['chars_total']} chars "
          f"(~{bare['est_tokens_in']} tokens in)")
    print(f"[quote] with registry attached: "
          f"{with_registry['chars_total']} chars "
          f"(+{delta_chars} inline) · skill_files: "
          f"{[Path(p).name for p in with_registry['skill_files']]}")
    print("[quote] on session-capable backends the registry rides "
          "along as a --file attachment (no inline chars); decide "
          "from accuracy per token after real runs — never pay "
          "unmeasured")


def main() -> None:
    with TemporaryDirectory(prefix="ranger-ontology-") as directory:
        root = Path(directory)
        registry = seed_project(root)
        resolve(GOAL_TERMS)

        agent = ranger.Ranger(cwd=root)

        # the compiled question, answered mechanically (0 agent calls):
        # which services import the payments gateway?
        gate_cmd = compile_gate(root)
        answer = subprocess.run(gate_cmd, shell=True, capture_output=True,
                                text=True)
        dependents = answer.stdout.split()
        print(f"[compile] {QUESTION}")
        print(f"    $ {gate_cmd}")
        print(f"    -> {len(dependents)} service(s): "
              f"{[Path(p).name for p in dependents]}")
        print(f"    gate verdict (any dependent at all): "
              f"{agent.gate(gate_cmd)}")

        print_quote_comparison(agent, registry)

        # costs proves the promise: this script made ZERO agent calls
        print(f"[costs] agent calls used by this demo: "
              f"{agent.costs['calls']}")


if __name__ == "__main__":
    main()
