"""Documentation & examples coverage gates.

These tests fail when the code and the docs drift apart:
- every public Ranger method and module function appears in docs/API.md
- every constructor setting is documented
- every example compiles, is main-guarded, and uses only shipped API

"No docs, no merge" as a mechanical gate, not a promise.
"""

import importlib.util
import inspect
import py_compile
import re
import struct
import subprocess
import sys
from pathlib import Path

import pytest

import ranger
import rangers
from ranger import Ranger
from ranger._util import _RUN_KEYS

REPO = Path(__file__).resolve().parent.parent
API_TEXT = (REPO / "docs" / "API.md").read_text()
README_TEXT = (REPO / "README.md").read_text()
COMMANDS_TEXT = (REPO / "docs" / "commands.md").read_text()
CHEATSHEET_SOURCE = (REPO / "scripts" / "cheatsheet.py").read_text()
CALLABLE_TEXT = (REPO / "docs" / "CALLABLE.md").read_text()

# Backends the PACKAGE itself ships, snapshotted at import time (a test
# registering a custom backend must not turn this pin order-dependent).
BUILTIN_BACKENDS = frozenset(ranger._BACKEND_CLASSES)

PUBLIC_METHODS = [
    name for name, _ in inspect.getmembers(Ranger, predicate=inspect.isfunction)
    if not name.startswith("_")
]
CTOR_PARAMS = [
    p for p in inspect.signature(Ranger.__init__).parameters if p != "self"
]
MODULE_PUBLIC = ["Ranger", "RangerError", "DEFAULT_MODEL", "register_backend",
                 "backends", "debate", "__version__",
                 # issue #75: the caller's tamper-evidence check
                 "verify_chain",
                 # issue #72: the ONE machine-classifiable infra check —
                 # exported from the package, so the docs gate covers it
                 "is_infra_failure",
                 # issue #68: the shareable board object — a module-level
                 # export (like debate), documented as `ranger.Board`
                 "Board"]


def test_api_documents_every_public_method():
    missing = [m for m in PUBLIC_METHODS if f"`{m}" not in API_TEXT]
    assert not missing, (
        f"docs/API.md is missing methods: {missing} — document them or remove them"
    )


def test_api_documents_every_constructor_setting():
    missing = [p for p in CTOR_PARAMS if f"`{p}" not in API_TEXT]
    assert not missing, (
        f"docs/API.md is missing constructor settings: {missing}"
    )


def test_api_documents_module_level_api():
    missing = [n for n in MODULE_PUBLIC if n not in API_TEXT]
    assert not missing, f"docs/API.md is missing module attributes: {missing}"


def test_readme_links_the_reference_and_catalog():
    assert "docs/API.md" in README_TEXT          # API reference reachable
    assert "docs/commands.md" in README_TEXT     # command catalog reachable
    assert "docs/PARADIGM.md" in README_TEXT     # design backbone reachable
    assert "docs/ARCHITECTURE.md" in README_TEXT # codebase tour reachable
    assert "docs/PUBLISHING.md" in README_TEXT   # release checklist reachable
    assert "SKILL.md" in README_TEXT              # agent instructions reachable
    assert "backend" in API_TEXT                 # backends documented


def test_cheatsheet_is_embedded_and_covers_the_shipped_surface():
    """The README image is generated data, not a stale opaque artifact."""
    image = REPO / "docs" / "cheatsheet.png"
    assert 'src="https://raw.githubusercontent.com/AlexKay28/rangers/' in README_TEXT
    assert image.is_file() and image.stat().st_size > 20_000
    # PNG IHDR: dimensions remain legible on GitHub, no Pillow dependency in CI.
    with image.open("rb") as f:
        assert f.read(8) == b"\x89PNG\r\n\x1a\n"
        assert f.read(4) == b"\x00\x00\x00\r" and f.read(4) == b"IHDR"
        width, height = struct.unpack(">II", f.read(8))
    assert width >= 1000 and height >= 1200
    # Public commands and the extensibility seam must occur in the source
    # data that renders the card. New API -> this gate reminds us to redraw.
    for command in ("ask", "do", "edit", "write", "check", "critique", "diagnose", "lint", "read", "search", "summarize", "test", "trace",
                    "gate", "until", "review", "challenge", "second_opinion",
                    "refine_with", "debate", "register_backend"):
        assert command in CHEATSHEET_SOURCE, (
            f"cheatsheet misses {command} — update scripts/cheatsheet.py and redraw")
    assert "ranger.__version__" in CHEATSHEET_SOURCE  # version is not hardcoded


def test_callable_guide_covers_safe_agent_workflows():
    assert not CALLABLE_TEXT.startswith("---")
    for detail in ("pip install rangers", "import ranger", "gate_cmd=",
                   "max_iter", "RangerError", "KeyboardInterrupt",
                   "subprocess.run", "subprocess.Popen", "OpenRouter",
                   "AlexKay28/ranger", "ranger execution bug"):
        assert detail in CALLABLE_TEXT, f"CALLABLE.md misses {detail!r}"


def test_examples_compile_and_are_main_guarded():
    example_files = sorted((REPO / "examples").rglob("*.py"))
    assert example_files, "no examples found"
    for path in example_files:
        py_compile.compile(path, doraise=True)
        spec = importlib.util.spec_from_file_location(path.stem, path)
        mod = importlib.util.module_from_spec(spec)
        t0 = __import__("time").perf_counter()
        spec.loader.exec_module(mod)          # importing must be side-effect-free
        assert __import__("time").perf_counter() - t0 < 2.0, f"{path.name} does work at import"
        assert hasattr(mod, "main"), f"{path.name} lacks a main guard"
        assert "if __name__" in path.read_text(), f"{path.name} has no __main__ gate"


def test_examples_use_only_shipped_api():
    for path in sorted((REPO / "examples").rglob("*.py")):
        src = path.read_text()
        api = rangers if re.search(r"^(?:import|from) rangers\b", src, re.M) else ranger
        shipped = {name for name in dir(api.Ranger) + dir(api) if not name.startswith("_")}
        used = {
            name
            for tup in re.findall(
                r"agent\.(\w+)\(|rangers?\.Ranger\.(\w+)\(|rangers?\.(\w+)", src
            )
            for name in tup
            if name and not name.startswith("_")
        }
        unshipped = used - shipped - {"Path"}
        assert not unshipped, f"{path.name} uses unshipped API: {unshipped}"


def test_every_shipped_command_has_an_example_usage():
    """Every public API surface must appear somewhere in examples/."""
    all_example_text = "\n".join(
        p.read_text() for p in sorted((REPO / "examples").rglob("*.py"))
    )
    for command in ("ask", "read", "summarize", "write", "do", "edit", "search", "trace", "test", "lint", "diagnose", "critique", "check",
                    "gate", "until", "models", "with_config",
                    # multi-agent interactions (v0.6)
                    "review", "challenge", "second_opinion", "refine_with",
                    "debate",
                    # token-spend control + recoverable mutations (v0.7)
                    "quote", "snapshot", "rollback",
                    # issue #78-era public additions, enforceably taught:
                    # the caller-side chain audit, the ONE machine-readable
                    # infra predicate, and the shareable board object
                    "verify_chain", "is_infra_failure", "Board"):
        assert f".{command}(" in all_example_text or f"Ranger.{command}" in all_example_text or f"ranger.{command}(" in all_example_text, (
            f"no example demonstrates {command}"
        )


# --- commands.md catalog gates -------------------------------------------

_CATALOG_HEADER = re.compile(r"^### `(?:ranger\.)?(?:Ranger\.|agent\.)?(\w+)\s*\(",
                             re.MULTILINE)


def _catalog_sections(text):
    """Split commands.md into (shipped_area, planned_area) by tier headers."""
    planned_from = text.find("## 🔜")
    return text[:planned_from], text[planned_from:]


def test_commands_catalog_matches_shipped_surface():
    """The ✅ tier of commands.md must equal the real public API, no drift."""
    shipped_area, planned_area = _catalog_sections(COMMANDS_TEXT)
    catalog = set(_CATALOG_HEADER.findall(shipped_area))
    expected = set(PUBLIC_METHODS) | {"debate", "Board"}
    assert catalog == expected, (
        f"commands.md ✅ tier drifted: undocumented {expected - catalog}, "
        f"ghost entries {catalog - expected} — sync docs/commands.md with "
        f"the ranger/ package"
    )


def test_commands_catalog_planned_tier_only_lists_unshipped():
    """The 🔜/🌱 tiers may only list names that are NOT shipped yet.

    The former name whitelist outlived its members (`fix`, `transform`,
    `commit` all shipped); the honest general gate is the shipped-set
    overlap: a method that exists must never sit in a planned tier.
    """
    _, planned_area = _catalog_sections(COMMANDS_TEXT)
    listed = set(_CATALOG_HEADER.findall(planned_area))
    shipped = set(PUBLIC_METHODS) | {"debate"}
    assert not (listed & shipped), (
        f"commands.md lists shipped methods as planned: {listed & shipped}"
    )


def test_commands_with_config_list_pins_every_run_key():
    """The with_config paragraph must enumerate the REAL key set.

    The policy-only trio `skills_budget`/`evidence`/`env_deny` has no
    constructor keyword, so with_config docs are its ONLY policy path —
    a drift here hides those keys entirely.
    """
    with_config_para = COMMANDS_TEXT.split("`agent.with_config")[1].split("###")[0]
    missing = [k for k in _RUN_KEYS if f"`{k}`" not in with_config_para]
    assert not missing, (
        f"commands.md with_config list misses keys: {missing} — regenerate "
        f"the list from ranger._util._RUN_KEYS (plus cwd)"
    )


def test_commands_backend_enumeration_covers_every_shipped_backend():
    """Doc enumerations must not silently drop a registered backend —
    the catalog once omitted `claude` while the package shipped it."""
    missing = [b for b in sorted(BUILTIN_BACKENDS) if b not in COMMANDS_TEXT]
    assert not missing, (
        f"docs/commands.md backend enumeration misses registered "
        f"backends: {missing} — sync it with ranger._backends"
    )


# --- README gates ----------------------------------------------------------

def test_readme_examples_use_only_shipped_api():
    """Code blocks in README must not reference unshipped methods."""
    shipped = set(dir(Ranger)) | {"models", "Ranger"} | set(dir(ranger))
    shipped = {s for s in shipped if not s.startswith("_")}
    used = {
        name
        for tup in re.findall(
            r"agent\.(\w+)\(|ranger\.Ranger\.(\w+)\(|ranger\.(\w+)",
            README_TEXT,
        )
        for name in tup
        if name and not name.startswith("_")
    }
    unshipped = used - shipped - {"Path"}
    assert not unshipped, f"README uses unshipped API: {unshipped}"


def test_readme_install_command_matches_pypi_distribution():
    """README's pip install line must match the actual PyPI project name."""
    pyproject = (REPO / "pyproject.toml").read_text()
    match = re.search(r'^name\s*=\s*"([^"]+)"', pyproject, re.MULTILINE)
    assert match, "cannot find project name in pyproject.toml"
    dist_name = match.group(1)
    assert f"pip install {dist_name}" in README_TEXT, (
        f"README must show `pip install {dist_name}` (the PyPI distribution)"
    )


def test_readme_carries_pypi_badges():
    """Version + downloads badges keep the README/PyPI landing page honest."""
    assert "img.shields.io/pypi/v/" in README_TEXT, "PyPI version badge missing"
    assert "img.shields.io/pypi/dm/" in README_TEXT, "downloads badge missing"


# --- doc-claim truth gates (issue #78) ---------------------------------------
#
# README.md and CALLABLE.md make capability claims; each registered claim is
# pinned here to (a) an anchor snippet that must remain in the named doc
# prose and (b) the pinning test(s) whose NAME must appear next to the
# claim in that doc. Two failure modes are both mechanical now:
# a claim losing its citation, and a citation outliving its test.
#
# Anchors are short verbatim fragments of the claim sentence; tests are
# cited inline (backticked) so the prose stays prose — no claims tables.

_DOC_TEXTS = {"README": README_TEXT, "CALLABLE": CALLABLE_TEXT}

CLAIMS = [
    # issue #60 — capacity classification + fixed backoff; session strip
    ("README", "paces retries with a fixed escalating backoff",
     ["test_capacity_retries_sleep_the_escalating_schedule"]),
    ("CALLABLE", "backs off retries 2.0",
     ["test_capacity_retries_sleep_the_escalating_schedule"]),
    ("README", "is ALWAYS stripped from children",
     ["test_session_id_is_stripped_from_the_child_by_default"]),
    # issue #61 — lean_env curated child environment
    ("README", "nothing inherited can boot the per-runner fleet",
     ["test_lean_strips_invasive_inherited_vars"]),
    ("CALLABLE", "drops every inherited OPENCODE_*/MCP/plugin var",
     ["test_lean_strips_invasive_inherited_vars"]),
    # issue #62 — child_limits per-child rlimits
    ("README", "own rlimits via a `prlimit` wrapper",
     ["test_policy_prefixes_the_sync_spawn_argv"]),
    ("CALLABLE", "one runaway dies at ITS limit instead",
     ["test_policy_prefixes_the_sync_spawn_argv"]),
    # issue #63 — capacity_check pre-spawn sensing
    ("README", "measured numbers in the message",
     ["test_near_limit_memory_refuses_before_spawn_with_measured_numbers"]),
    ("CALLABLE", "refuses with `RangerCapacityError` before any spawn",
     ["test_near_limit_memory_refuses_before_spawn_with_measured_numbers"]),
    # issue #72 — is_infra_failure, one machine-checkable branch
    ("CALLABLE", "while ordinary verdict-ish failures stay",
     ["test_issue72_econnreset_evidence_line_is_infra",
      "test_capacity_refusal_is_infra_but_never_retried"]),
    # issue #74 — idempotent_effectful run_log-backed replay guard
    ("CALLABLE", "already landed",
     ["test_edit_retried_after_post_write_death_noops"]),
    ("CALLABLE", "No run_log, no protection",
     ["test_run_log_off_means_no_protection_and_no_files"]),
    # issue #75 — prev hash chain + caller-side verify_chain
    ("CALLABLE", "chains it to its predecessor",
     ["test_deleted_middle_row_breaks_at_exact_index",
      "test_verify_chain_is_exported_caller_tooling"]),
    # issue #76 — loop predicate rows in the run_log
    ("CALLABLE", "one loop-outcome record",
     ["test_achieved_round_two_carries_gate_command_predicate"]),
    # issue #68 — ranger.Board opt-in cross-agent visibility
    ("README", "pure fact calls exempt on both sides",
     ["test_completed_ask_posts_exactly_one_row",
      "test_pure_labels_never_post"]),
    ("CALLABLE", "posts a named",
     ["test_completed_ask_posts_exactly_one_row"]),
    ("CALLABLE", "excluded on BOTH sides",
     ["test_pure_labels_never_post",
      "test_header_is_pinned_verbatim"]),
]

# A doc-cited test name is a BACKTICKED `test_*` token: prose paths
# (`tests/test_x.py`) and example payloads (`"test_id"`) are not citations.
_DOC_TEST_TOKEN = re.compile(r"(?<=`)test_[a-z0-9_]+(?=`)")
_NORM = lambda s: " ".join(s.split())


def _suite_test_names():
    """Every test function defined anywhere under tests/."""
    names = set()
    for path in (REPO / "tests").glob("test_*.py"):
        names.update(re.findall(r"def (test_[a-z0-9_]+)\(", path.read_text()))
    return names


def test_docs_cite_only_tests_that_exist():
    """Any `test_*` name README/CALLABLE cite must be a real suite test.

    A citation that outlives its test is exactly as dishonest as an
    uncited claim: this gate makes every doc-cited test name resolvable,
    so deleting/renaming a pinned test reddens the docs suite.
    """
    real = _suite_test_names()
    for doc, text in _DOC_TEXTS.items():
        ghosts = sorted(set(_DOC_TEST_TOKEN.findall(text)) - real)
        assert not ghosts, (
            f"{doc}.md cites tests that do not exist: {ghosts} — fix the "
            f"citation or the suite, they must not drift"
        )


def test_capability_claims_stay_pinned_to_their_tests():
    """Every registered capability claim keeps its anchor AND citation.

    The registry is the curated enumerable of the claims the narrative
    docs make: drop the anchor (claim rewritten away) or the cited test
    name from the doc prose and this gate fails — docs are derived
    artifacts, not marketing.
    """
    for doc, anchor, tests in CLAIMS:
        text = _NORM(_DOC_TEXTS[doc])
        assert _NORM(anchor) in text, (
            f"{doc}.md lost the claim anchor {anchor!r} — rewrite the "
            f"registry entry with the new prose or restore the claim"
        )
        missing = [t for t in tests if f"`{t}`" not in text]
        assert not missing, (
            f"{doc}.md claim {anchor!r} lost its test citations: {missing}"
        )


# --- ARCHITECTURE.md count gate ---------------------------------------------

def test_architecture_test_count_marker_matches_reality():
    """The `<!-- tests:N -->` marker in docs/ARCHITECTURE.md must equal the
    real collected test count. Adding/removing tests? Update the marker."""
    arch = (REPO / "docs" / "ARCHITECTURE.md").read_text()
    markers = re.findall(r"<!-- tests:(\d+) -->", arch)
    assert markers, (
        "docs/ARCHITECTURE.md lost its `<!-- tests:N -->` marker — re-add "
        "it next to the collected test count in the Quality posture bullet"
    )
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=str(REPO), capture_output=True, text=True, timeout=120,
    )
    tail = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    m = re.search(r"(\d+)\s+tests? (?:collected|selected)", tail)
    assert m, f"cannot parse collected count from pytest output: {tail!r}"
    collected = int(m.group(1))
    marked = {int(n) for n in markers}
    assert len(marked) == 1, "conflicting tests: markers in ARCHITECTURE.md"
    assert marked.pop() == collected, (
        f"docs/ARCHITECTURE.md claims {markers[0]} tests but the suite "
        f"collects {collected}. Update the `<!-- tests:{collected} -->` "
        f"marker (and the surrounding prose) in the Quality posture bullet."
    )


# --- ARCHITECTURE.md file-map gate -----------------------------------------

def test_architecture_file_map_covers_every_module():
    """The file map must describe the ACTUAL package layout.

    The module split (scripts/split_module.py) once left the map
    describing the pre-split monolith — pin the current truth: every
    `ranger/*.py` module appears in the map, and the stale pre-split
    phrasing is gone.
    """
    arch = (REPO / "docs" / "ARCHITECTURE.md").read_text()
    assert "The whole library" not in arch, (
        "ARCHITECTURE.md still describes the pre-split monolith "
        "('The whole library') — update the file map to the actual modules"
    )
    missing = [m.name for m in sorted((REPO / "ranger").glob("*.py"))
               if m.name not in arch]
    assert not missing, (
        f"ARCHITECTURE.md file map misses modules: {missing} — document "
        f"each module's role (read its module docstring)"
    )

def test_programmable_reference_covers_public_interface():
    reference = (REPO / "docs" / "PROGRAMMABLE.md").read_text()
    for name in rangers.__all__:
        assert f"`rangers.{name}" in reference, name
    for name in inspect.signature(rangers.Ranger).parameters:
        assert f"`{name}" in reference, name
    for name, method in inspect.getmembers(rangers.Ranger, inspect.isfunction):
        if not name.startswith("_"):
            assert f"`{name}" in reference, name
