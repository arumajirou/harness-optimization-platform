"""Incremental test selection (P04): source→test dependency graph, L0–L4 levels.

Domain is stdlib-only. The graph maps each test file to the source modules it
imports (ast-based, no execution). Unknown/dynamic dependencies mark the graph
incomplete → selection escalates to the full suite (conservative, fail-safe:
never silently skip a required test).
"""

from __future__ import annotations

import ast
import re
import sys
from dataclasses import dataclass
from pathlib import Path

_DYNAMIC_RE = re.compile(r"import_module\(\s*['\"]([\w.]+)['\"]")


@dataclass
class Graph:
    test_to_modules: dict[str, set[str]]
    module_to_tests: dict[str, set[str]]
    unresolvable: bool
    all_tests: tuple[str, ...]


@dataclass
class Selection:
    tests: list[str]
    level: int
    escalated: bool
    reason: str


def _resolve(repo: Path, dotted: str) -> str | None:
    target = repo.joinpath("src", *dotted.split(".")).with_suffix(".py")
    if target.exists():
        return target.relative_to(repo).as_posix()
    return None


def build_graph(repo: Path) -> Graph:
    repo = Path(repo)
    t2m: dict[str, set[str]] = {}
    m2t: dict[str, set[str]] = {}
    unres = False
    all_tests: list[str] = []
    for tf in sorted((repo / "tests").rglob("test_*.py")):
        rel = tf.relative_to(repo).as_posix()
        all_tests.append(rel)
        mods: set[str] = set()
        tree = ast.parse(tf.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                base = _resolve(repo, node.module)
                if base:
                    mods.add(base)
                else:
                    for alias in node.names:
                        resolved = _resolve(repo, f"{node.module}.{alias.name}")
                        if resolved:
                            mods.add(resolved)
                        else:
                            unres = True
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in sys.stdlib_module_names:
                        continue
                    resolved = _resolve(repo, alias.name)
                    if resolved:
                        mods.add(resolved)
                    else:
                        unres = True
            elif isinstance(node, ast.Call):
                src = ast.get_source_segment(tf.read_text(), node) or ""
                if _DYNAMIC_RE.search(src):
                    unres = True
        t2m[rel] = mods
        for m in mods:
            m2t.setdefault(m, set()).add(rel)
    return Graph(test_to_modules=t2m, module_to_tests=m2t, unresolvable=unres, all_tests=tuple(all_tests))


def select_for_changes(graph: Graph, changed_paths: list[str]) -> Selection:
    """Select tests for changed source paths; escalate when the graph is incomplete."""
    tests: set[str] = set()
    for path in changed_paths:
        tests.update(graph.module_to_tests.get(path, set()))
    if graph.unresolvable:
        return Selection(
            tests=list(graph.all_tests),
            level=3,
            escalated=True,
            reason="unknown/dynamic dependency: graph incomplete → full suite",
        )
    level = 1 if tests else 0
    return Selection(
        tests=sorted(tests),
        level=level,
        escalated=False,
        reason=f"changed {len(changed_paths)} path(s) → {len(tests)} dependent test(s)",
    )