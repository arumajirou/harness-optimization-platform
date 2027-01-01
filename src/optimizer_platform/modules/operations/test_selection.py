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
_SECURITY_TOKENS = ("security", "auth", "secret")


class GraphError(RuntimeError):
    """Raised when the dependency graph cannot be built (fail closed)."""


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
        try:
            tree = ast.parse(tf.read_text())
        except SyntaxError as exc:  # invalid graph → fail closed
            raise GraphError(f"cannot parse {rel}: {exc}") from exc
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


def apply_policy(graph: Graph, selection: Selection, changed_paths: list[str]) -> Selection:
    """Safety rules layered on top of raw selection (never narrows it)."""
    tests = set(selection.tests)
    reasons = [selection.reason]
    level = selection.level
    escalated = selection.escalated

    changed_lower = [p.lower() for p in changed_paths]
    if any(any(tok in p for tok in _SECURITY_TOKENS) for p in changed_lower):
        for t in graph.all_tests:
            if any(tok in t.lower() for tok in _SECURITY_TOKENS):
                tests.add(t)
        reasons.append("security change → mandatory security tests")

    if any(p == "uv.lock" or p.endswith(".lock") for p in changed_paths):
        for t in graph.all_tests:
            if t.startswith("tests/contract/") or t.startswith("tests/integration/"):
                tests.add(t)
        reasons.append("dependency lock change → contract/integration checks")

    if any(p.endswith("pyproject.toml") for p in changed_paths):
        escalated = True
        level = max(level, 3)
        tests = set(graph.all_tests)
        reasons.append("test-configuration change → full suite")
    elif any(p.endswith("Makefile") or p.startswith(".github/") for p in changed_paths):
        for t in graph.all_tests:
            if t.startswith("tests/contract/"):
                tests.add(t)
        reasons.append("configuration change → integration checks")

    return Selection(
        tests=sorted(tests),
        level=level,
        escalated=escalated,
        reason="; ".join(reasons),
    )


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
    for path in changed_paths:
        if path.startswith("src/") and path not in graph.module_to_tests:
            return Selection(
                tests=list(graph.all_tests),
                level=3,
                escalated=True,
                reason=f"changed source {path} absent from dependency graph → full suite",
            )
    return Selection(
        tests=sorted(tests),
        level=level,
        escalated=False,
        reason=f"changed {len(changed_paths)} path(s) → {len(tests)} dependent test(s)",
    )