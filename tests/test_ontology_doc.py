"""ONTOLOGY.md vocabulary-registry gates (issue #88).

ONTOLOGY.md registers ranger's own domain terms in the agent-ontology
contract shape: meaning | where it lives | pinned by. Both mechanical
halves of that contract are gated here, in the tests/test_docs.py
style (cite-existence and claim pinning, no parallel mechanism):

- every `ranger/<module>.py:Symbol` reference must resolve to a real
  importable attribute — a "where it lives" that drifted from the
  package reddens CI;
- every backticked `test_*` name cited as a pin must be a real suite
  test function — a pin that outlives its test is as dishonest as an
  uncited claim.

The registry itself is markdown tables + these gates only — no OWL,
no SHACL, no side artifacts.
"""

import importlib
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ONTOLOGY_TEXT = (REPO / "ONTOLOGY.md").read_text()

# `ranger/_engine.py:EngineMixin._run` — module file + class/attribute
# path under that module (module-level names carry no dot).
_WHERE = re.compile(r"`ranger/([a-z_]+)\.py:([A-Za-z_][A-Za-z0-9_.]*)`")
# A pin is a BACKTICKED test name, same token shape as test_docs.py.
_DOC_TEST_TOKEN = re.compile(r"(?<=`)test_[a-z0-9_]+(?=`)")

# The registry stays a registry: enough terms to be the vocabulary, not
# so many that entries stop being individually verified prose.
_MIN_TERMS, _MAX_TERMS = 20, 30


def _suite_test_names():
    """Every test function defined anywhere under tests/ (test_docs
    style — the single source of truth for resolvable citations)."""
    names = set()
    for path in (REPO / "tests").glob("test_*.py"):
        names.update(re.findall(r"def (test_[a-z0-9_]+)\(", path.read_text()))
    return names


def test_ontology_is_a_table_of_registered_terms():
    """Shape gate: a header, the contract sentence, and one row per
    term in markdown-table form (no OWL/Turtle machinery to drift)."""
    assert "# ranger — ontology" in ONTOLOGY_TEXT
    assert "PARADIGM.md" in ONTOLOGY_TEXT and "ARCHITECTURE.md" in ONTOLOGY_TEXT
    assert "| Term | Meaning | Where it lives | Pinned by |" in ONTOLOGY_TEXT
    rows = re.findall(r"^\| [^||]+ \|", ONTOLOGY_TEXT, re.MULTILINE)
    assert _MIN_TERMS <= len(rows) <= _MAX_TERMS, (
        f"ONTOLOGY.md registers {len(rows)} terms; keep the registry "
        f"between {_MIN_TERMS} and {_MAX_TERMS} individually-verified rows"
    )
    assert "SHACL" not in ONTOLOGY_TEXT and "owl:" not in ONTOLOGY_TEXT, (
        "the registry is markdown tables + gates only — no ontology "
        "machinery vocabulary may leak in"
    )


def test_ontology_where_it_lives_symbols_resolve():
    """Every `ranger/<module>.py:Symbol` reference in ONTOLOGY.md must
    resolve to a real attribute: import the named module and getattr the
    class path. A renamed symbol or a stale module fails here — the
    'where it lives' column cannot drift from the package."""
    refs = _WHERE.findall(ONTOLOGY_TEXT)
    assert refs, "ONTOLOGY.md carries no `ranger/x.py:Symbol` references"
    missing = []
    for mod_name, symbol in set(refs):
        try:
            mod = importlib.import_module(f"ranger.{mod_name}")
            obj = mod
            for part in symbol.split("."):
                obj = getattr(obj, part)
        except (ImportError, AttributeError):
            missing.append(f"ranger/{mod_name}.py:{symbol}")
    assert not missing, (
        f"ONTOLOGY.md cites symbols that do not resolve: {sorted(missing)} "
        f"— the registry drifted from the package; fix the term rows"
    )


def test_ontology_pins_only_tests_that_exist():
    """Any backticked `test_*` name ONTOLOGY.md cites as a pin must be
    a real suite test (same resolvability contract test_docs.py enforces
    for README/SKILL citations)."""
    real = _suite_test_names()
    ghosts = sorted(set(_DOC_TEST_TOKEN.findall(ONTOLOGY_TEXT)) - real)
    assert not ghosts, (
        f"ONTOLOGY.md pins tests that do not exist: {ghosts} — fix the "
        f"pin or restore the test, they must not drift"
    )


def test_ontology_every_row_pins_something():
    """Each registered term must be pinned: no prose-only rows. A row
    reuses at least one cited test, so deleting every pin of a term
    reddens the suite — the registry cannot decay into a glossary."""
    rows = [
        line for line in ONTOLOGY_TEXT.splitlines()
        if line.startswith("| ") and " Where it lives " not in line
        and not set(line) <= {"|", "-", " ", ":"}
    ]
    unpinned = []
    for row in rows:
        term = row.split("|")[1].strip()
        if not _DOC_TEST_TOKEN.search(row):
            unpinned.append(term)
    assert not unpinned, (
        f"ONTOLOGY.md rows without a `test_*` pin: {unpinned} — every "
        f"registered term needs an existing test that fails if it drifts"
    )
