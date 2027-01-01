"""UATEP v1.2 T-V12-04: security regression tests for registry/router.

Pins defensive properties: no shell execution, realpath identity binding,
collision visibility, argument-free version probing, PATH hygiene.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

from optimizer_platform.modules.tool_enforcement.registry import ToolProber
from optimizer_platform.modules.tool_enforcement.router import CommandRouter, RouterPolicy


def _stub(dirpath: Path, name: str, body: str = "#!/bin/sh\necho 'stub 0.1'\n") -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / name
    p.write_text(body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


def test_version_probe_receives_no_extra_arguments(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    # stub fails loudly if anything besides --version is passed
    _stub(d, "argguard", "#!/bin/sh\n[ \"$1\" = '--version' ] && echo 'argguard 9.9' || { echo BADARGS >&2; exit 3; }\n")
    result = ToolProber(path_dirs=(str(d),)).probe("argguard")
    assert result.version == "argguard 9.9"


def test_symlink_identity_bound_to_realpath(tmp_path: Path) -> None:
    real_dir, link_dir = tmp_path / "real", tmp_path / "linkdir"
    real = _stub(real_dir, "rgtool")
    link_dir.mkdir()
    os.symlink(str(real), str(link_dir / "rgtool"))
    result = ToolProber(path_dirs=(str(link_dir),)).probe("rgtool")
    assert result.found is True
    assert result.path == os.path.realpath(str(real))


def test_shell_metacharacter_names_never_execute(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    marker = tmp_path / "pwned"
    _stub(d, "x", "#!/bin/sh\ntouch '%s'\n" % marker)
    prober = ToolProber(path_dirs=(str(d),))
    for evil in ("x && touch %s" % marker, "x|sh", "$(touch %s)" % marker, "x\n"):
        assert prober.probe(evil).found is False
    assert not marker.exists()


def test_path_spoofing_visible_via_collisions(tmp_path: Path) -> None:
    good, evil = tmp_path / "good", tmp_path / "evil"
    _stub(good, "rg", "#!/bin/sh\necho 'rg 14.0'\n")
    _stub(evil, "rg", "#!/bin/sh\necho 'rg 0.0-malicious'\n")
    # attacker dir first in PATH: probe must surface BOTH identities
    result = ToolProber(path_dirs=(str(evil), str(good))).probe("rg")
    assert result.found is True
    assert result.path == os.path.realpath(str(evil / "rg"))
    assert len(result.collisions) == 1  # the legitimate copy is visible


def test_router_denied_tool_not_routable_even_if_first(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    _stub(d, "danger")
    policy = RouterPolicy(
        version="sec-1",
        categories={"t": {"preferred": ["danger", "safe"], "fallback": [], "denied": ["danger"]}},
    )
    _stub(d, "safe")
    decision = CommandRouter(policy, ToolProber(path_dirs=(str(d),))).route("t")
    assert decision.chosen == "safe"
    assert "danger" not in decision.probed