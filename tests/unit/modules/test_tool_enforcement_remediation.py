"""RED tests for judge findings N-02..N-06 (independent review 2027-01-01)."""
from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest

from optimizer_platform.modules.tool_enforcement.evidence import EvidenceStore
from optimizer_platform.modules.tool_enforcement.registry import ToolProber
from optimizer_platform.modules.tool_enforcement.router import (
    CategoryPolicy,
    CommandRouter,
    RouterPolicy,
)


def _stub(dirpath: Path, name: str, body: str = "#!/bin/sh\necho 'stub 1.0'\n") -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / name
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


def _decision(chosen_path: str = "/usr/bin/rg"):
    from optimizer_platform.modules.tool_enforcement.router import RouteDecision
    return RouteDecision(
        category="text_search", chosen="rg", policy_version="pol-1",
        probed=("rg",), used_fallback=False, chosen_path=chosen_path,
    )


# N-02: real hash chain — deletion / reorder / duplication must be detected
def test_chain_detects_deletion_and_reorder(tmp_path: Path) -> None:
    path = tmp_path / "ev.jsonl"
    store = EvidenceStore(path)
    for i in range(3):
        store.record(decision=_decision(), exit_code=0, stdout_sha256=str(i) * 64, duration_ms=1.0)
    lines = path.read_text().splitlines()
    assert len(lines) == 3
    # deletion of middle record
    path.write_text(lines[0] + "\n" + lines[2] + "\n")
    with pytest.raises(ValueError, match="tamper"):
        EvidenceStore(path).verify_chain()
    # reorder
    path.write_text(lines[1] + "\n" + lines[0] + "\n" + lines[2] + "\n")
    with pytest.raises(ValueError, match="tamper"):
        EvidenceStore(path).verify_chain()
    # duplication
    path.write_text(lines[0] + "\n" + lines[0] + "\n")
    with pytest.raises(ValueError, match="tamper"):
        EvidenceStore(path).verify_chain()


def test_chain_malformed_line_is_tamper_not_crash(tmp_path: Path) -> None:
    path = tmp_path / "ev.jsonl"
    store = EvidenceStore(path)
    store.record(decision=_decision(), exit_code=0, stdout_sha256="a" * 64, duration_ms=1.0)
    path.write_text(path.read_text() + "{broken json\n")
    with pytest.raises(ValueError, match="tamper"):
        EvidenceStore(path).verify_chain()


# N-03: decision/evidence bind probe-resolved realpath
def test_route_decision_binds_realpath(tmp_path: Path) -> None:
    real, link = tmp_path / "real", tmp_path / "link"
    real_target = _stub(real, "rg")
    link.mkdir()
    import os
    os.symlink(str(real_target), str(link / "rg"))
    router = CommandRouter(
        RouterPolicy(version="p", categories={"t": {"preferred": ["rg"]}}),
        ToolProber(path_dirs=(str(link),)),
    )
    decision = router.route("t")
    assert decision.chosen_path == str(real_target)
    store = EvidenceStore(tmp_path / "ev.jsonl")
    rec = store.record(decision=decision, exit_code=0, stdout_sha256="b" * 64, duration_ms=1.0)
    assert rec.chosen_path == str(real_target)


# N-04: string-typed policy fields are rejected, not silently split
def test_from_mapping_rejects_string_fields() -> None:
    with pytest.raises(ValueError, match="must be a list"):
        CategoryPolicy.from_mapping({"preferred": "grep", "denied": []})
    with pytest.raises(ValueError, match="must be a list"):
        CategoryPolicy.from_mapping({"preferred": ["grep"], "denied": "grep"})


# N-05: non-zero exit --version yields no version identity
def test_version_probe_requires_zero_exit(tmp_path: Path) -> None:
    _stub(tmp_path / "bin", "failver", "#!/bin/sh\necho 'err 1.2' >&2\nexit 3\n")
    result = ToolProber(path_dirs=(str(tmp_path / "bin"),)).probe("failver")
    assert result.found is True
    assert result.version is None


# N-06: preferred∩fallback probed once
def test_no_double_probe_of_fallback_overlap(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    _stub(d, "onlyone")
    router = CommandRouter(
        RouterPolicy(version="p", categories={
            "t": {"preferred": ["missing_a", "onlyone"], "fallback": ["onlyone", "missing_b"]},
        }),
        ToolProber(path_dirs=(str(d),)),
    )
    decision = router.route("t")
    assert decision.chosen == "onlyone"
    assert decision.probed.count("onlyone") == 1