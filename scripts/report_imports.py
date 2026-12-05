#!/usr/bin/env python3
"""Clean report: per ranger/*.py module, the KEPT vs DEAD imported names."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _bindings(node):
    """[(local name, lineno)] for one import statement's aliases —
    `import a.b as c` binds c, `from x import a as b` binds b."""
    flat = isinstance(node, ast.Import)
    names = (a.asname or a.name.split(".")[0] if flat
             else a.asname or a.name for a in node.names)
    return [(name, node.lineno) for name in names]


def imported_names(tree):
    names = {}
    imports = [n for n in ast.walk(tree)
               if isinstance(n, (ast.Import, ast.ImportFrom))]
    for node in imports:
        for name, lineno in _bindings(node):
            names.setdefault(name, lineno)
    return names


def _root_name(node):
    """The leftmost `Name` of an attribute chain (a.b.c -> a), or None."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


def used_names(tree):
    used = set()
    for node in ast.walk(tree):
        used.update(_names_bound_by(node))
    return used


def _names_bound_by(node):
    """The local names one AST node reads or binds."""
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Attribute):
        root = _root_name(node)
        return [root] if root else []
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    return []



for f in sorted((ROOT / "ranger").glob("*.py")):
    tree = ast.parse(f.read_text())
    imports = imported_names(tree)
    used = used_names(tree)
    dead = sorted(n for n in imports if n != "annotations" and n not in used)
    kept = sorted(n for n in imports if n in imports and n in used)
    print(f"== {f.name}: {len(dead)} dead / {len(kept)} kept")
    print("   KEPT:", ", ".join(kept))
    print("   DEAD:", ", ".join(dead))
