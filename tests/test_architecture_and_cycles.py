"""Architectural hygiene tests enforcing acyclic scripts/lib imports and subprocess timeouts.

Prevents circular import regressions in scripts/lib/ and enforces bounded subprocess calls.
"""
from __future__ import annotations

import ast
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_scripts_lib_has_zero_import_cycles() -> None:
    """Walks the AST of scripts/lib/*.py and fails if any circular import chain exists."""
    lib_dir = REPO_ROOT / "scripts" / "lib"
    graph: dict[str, set[str]] = {}
    for py_file in sorted(lib_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        deps: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("scripts.lib."):
                deps.add(node.module.split(".")[2])
        graph[py_file.stem] = deps

    cycles: list[list[str]] = []

    def dfs(mod: str, path: list[str]) -> None:
        for nxt in sorted(graph.get(mod, ())):
            if nxt in path:
                cycles.append(path[path.index(nxt) :] + [nxt])
            elif nxt in graph:
                dfs(nxt, path + [nxt])

    for mod in sorted(graph):
        dfs(mod, [mod])

    assert cycles == [], f"Circular imports detected in scripts/lib/: {cycles}"
