"""RED tests for UATEP v1.2 T-V12-02 Command Router."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from optimizer_platform.modules.tool_enforcement.registry import ToolProber
from optimizer_platform.modules.tool_enforcement.router import (
    CommandRouter,
    RouterError,
    RouterPolicy,
)


def _stub(dirpath: Path, name: str) -> None:
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / name
    p.write_text("#!/bin/sh\necho stub\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture()
def bins(tmp_path: Path) -> tuple[str, ToolProber]:
    d = tmp_path / "bin"
    for name in ("rg", "fd", "grep", "altsearch"):
        _stub(d, name)
    return str(d), ToolProber(path_dirs=(str(d),))


POLICY = RouterPolicy(
    version="pol-1",
    categories={
        "text_search": {"preferred": ["rg", "grep"], "fallback": ["altsearch"], "denied": ["fd"]},
    },
)


def test_route_prefers_first_available(bins: tuple[str, ToolProber]) -> None:
    _, prober = bins
    decision = CommandRouter(POLICY, prober).route("text_search")
    assert decision.chosen == "rg"
    assert decision.policy_version == "pol-1"
    assert "rg" in decision.probed


def test_route_fallback_when_preferred_missing(bins: tuple[str, ToolProber]) -> None:
    d, _ = bins
    import os
    os.unlink(os.path.join(d, "rg"))
    decision = CommandRouter(POLICY, ToolProber(path_dirs=(d,))).route("text_search")
    assert decision.chosen == "grep"
    assert decision.used_fallback is False
    os.unlink(os.path.join(d, "grep"))
    decision2 = CommandRouter(POLICY, ToolProber(path_dirs=(d,))).route("text_search")
    assert decision2.chosen == "altsearch"
    assert decision2.used_fallback is True


def test_route_never_selects_denied(bins: tuple[str, ToolProber]) -> None:
    d, _ = bins
    import os
    os.unlink(os.path.join(d, "rg"))
    os.unlink(os.path.join(d, "grep"))
    policy = RouterPolicy(
        version="pol-1",
        categories={"text_search": {"preferred": ["fd"], "fallback": [], "denied": ["fd"]}},
    )
    with pytest.raises(RouterError, match="no available tool"):
        CommandRouter(policy, ToolProber(path_dirs=(d,))).route("text_search")


def test_route_unknown_category(bins: tuple[str, ToolProber]) -> None:
    _, prober = bins
    with pytest.raises(RouterError, match="unknown category"):
        CommandRouter(POLICY, prober).route("quantum_search")