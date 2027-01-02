"""P04 RED controls: incremental test selection (L0–L4)."""
from __future__ import annotations

from pathlib import Path

import pytest

from optimizer_platform.modules.operations.test_selection import (
    Selection,
    build_graph,
    select_for_changes,
)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    src = tmp_path / "src" / "pkg"
    (src / "core").mkdir(parents=True)
    (src / "core" / "alpha.py").write_text("VALUE = 1\n")
    (src / "core" / "beta.py").write_text("VALUE = 2\n")
    tests = tmp_path / "tests" / "unit"
    tests.mkdir(parents=True)
    (tests / "test_alpha.py").write_text("from pkg.core.alpha import VALUE\n")
    (tests / "test_beta.py").write_text("from pkg.core.beta import VALUE\n")
    (tests / "test_shared.py").write_text("from pkg.core import alpha, beta\n")
    return tmp_path


def test_changed_module_selects_its_tests(repo: Path) -> None:
    graph = build_graph(repo)
    sel = select_for_changes(graph, ["src/pkg/core/alpha.py"])
    assert "tests/unit/test_alpha.py" in sel.tests
    assert "tests/unit/test_shared.py" in sel.tests
    assert "tests/unit/test_beta.py" not in sel.tests


def test_shared_interface_change_triggers_broader_selection(repo: Path) -> None:
    graph = build_graph(repo)
    sel = select_for_changes(graph, ["src/pkg/core/alpha.py"])
    assert sel.level >= 1


def test_unknown_dependency_expands_to_full_suite(repo: Path) -> None:
    (repo / "tests" / "unit" / "test_dynamic.py").write_text(
        "import importlib\nmod = importlib.import_module('pkg.core.mystery')\n"
    )
    graph = build_graph(repo)
    sel = select_for_changes(graph, ["src/pkg/core/alpha.py"])
    assert sel.escalated is True
    assert sel.level >= 3


def test_decision_recorded(repo: Path) -> None:
    graph = build_graph(repo)
    sel = select_for_changes(graph, ["src/pkg/core/alpha.py"])
    assert isinstance(sel, Selection)
    assert sel.reason