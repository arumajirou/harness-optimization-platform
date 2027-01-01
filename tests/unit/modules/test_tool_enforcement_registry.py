"""RED tests for UATEP v1.2 T-V12-01 Tool Capability Registry prober."""
from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from optimizer_platform.modules.tool_enforcement.registry import ProbeResult, ToolProber


def _stub(dirpath: Path, name: str, body: str) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / name
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


def test_probe_finds_stub_and_parses_version(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    _stub(d, "fakeutil", "#!/bin/sh\necho 'fakeutil 1.2.3'\n")
    result = ToolProber(path_dirs=(str(d),)).probe("fakeutil")
    assert isinstance(result, ProbeResult)
    assert result.found is True
    assert result.path == os.path.realpath(str(d / "fakeutil"))
    assert result.version == "fakeutil 1.2.3"
    assert result.collisions == ()


def test_probe_missing_tool(tmp_path: Path) -> None:
    d = tmp_path / "empty"
    d.mkdir()
    result = ToolProber(path_dirs=(str(d),)).probe("no_such_tool_xyz")
    assert result.found is False
    assert result.path is None


def test_probe_collision_detection(tmp_path: Path) -> None:
    d1, d2 = tmp_path / "b1", tmp_path / "b2"
    _stub(d1, "fakeutil", "#!/bin/sh\necho one\n")
    _stub(d2, "fakeutil", "#!/bin/sh\necho two\n")
    result = ToolProber(path_dirs=(str(d1), str(d2))).probe("fakeutil")
    assert result.found is True
    assert len(result.collisions) == 1


def test_probe_version_timeout_returns_none(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    _stub(d, "hangutil", "#!/bin/sh\nsleep 30\n")
    result = ToolProber(timeout=0.5, path_dirs=(str(d),)).probe("hangutil")
    assert result.found is True
    assert result.version is None


def test_probe_rejects_path_like_names(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    _stub(d, "evil", "#!/bin/sh\necho pwned\n")
    prober = ToolProber(path_dirs=(str(d),))
    for bad in ("", "a/b", "../evil", "evil; rm -rf /"):
        result = prober.probe(bad)
        assert result.found is False, bad