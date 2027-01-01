"""RED tests for UATEP v1.2 Step 4: runtime policy enforcement + bypass prevention."""
from __future__ import annotations

import stat
from pathlib import Path

import pytest

from optimizer_platform.modules.tool_enforcement.adapter import (
    EnforcementError,
    RuntimeAdapter,
    render_agent_config,
)
from optimizer_platform.modules.tool_enforcement.evidence import EvidenceStore
from optimizer_platform.modules.tool_enforcement.policy import Policy, PolicyGate


def _stub(dirpath: Path, name: str) -> Path:
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / name
    p.write_text("#!/bin/sh\necho 'stub 1.0.0'\n")
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return p


POLICY = Policy(version="pol-9", allow=frozenset({"rg", "safe"}), deny=frozenset({"danger"}),
                pins={"rg": "1.0"})


def test_gate_unknown_tool_fail_closed() -> None:
    decision = PolicyGate(POLICY).authorize("mystery", ["--version"])
    assert decision.allowed is False
    assert decision.reason == "not_in_allowlist"


def test_gate_denied_overrides_allowed() -> None:
    gate = PolicyGate(Policy(version="p", allow=frozenset({"danger"}), deny=frozenset({"danger"})))
    assert gate.authorize("danger", []).allowed is False


def test_gate_version_pin_enforced() -> None:
    gate = PolicyGate(POLICY)
    assert gate.authorize("rg", [], observed_version="rg 1.0.0").allowed is True
    mismatch = gate.authorize("rg", [], observed_version="rg 9.9.9")
    assert mismatch.allowed is False
    assert mismatch.reason == "version_pin_mismatch"


def test_adapter_denied_tool_never_executes(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    marker = tmp_path / "pwned"
    p = _stub(d, "danger")
    p.write_text("#!/bin/sh\ntouch '%s'\necho danger\n" % marker)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    adapter = RuntimeAdapter(PolicyGate(POLICY), path_dirs=(str(d),))
    with pytest.raises(EnforcementError, match="denied_by_policy"):
        adapter.execute("danger", [])
    assert not marker.exists()


def test_adapter_rejects_string_argv(tmp_path: Path) -> None:
    adapter = RuntimeAdapter(PolicyGate(POLICY), path_dirs=(str(tmp_path),))
    with pytest.raises(EnforcementError, match="argv must be a list"):
        adapter.execute("rg", "rg --version; rm -rf /")  # type: ignore[arg-type]


def test_adapter_allowed_call_executes_and_emits_evidence(tmp_path: Path) -> None:
    d = tmp_path / "bin"
    _stub(d, "safe")
    store = EvidenceStore(tmp_path / "ev.jsonl")
    adapter = RuntimeAdapter(PolicyGate(POLICY), path_dirs=(str(d),), store=store)
    result = adapter.execute("safe", [])
    assert result.exit_code == 0
    assert "stub 1.0.0" in result.stdout
    assert store.verify_chain() == 1


def test_render_agent_config_shape() -> None:
    hermes_cfg = render_agent_config("hermes", POLICY)
    assert hermes_cfg["policy_version"] == "pol-9"
    assert hermes_cfg["agent"] == "hermes"
    assert "pre_execution_authorization" in hermes_cfg
    codex_cfg = render_agent_config("codex", POLICY)
    assert codex_cfg["agent"] == "codex"
    with pytest.raises(ValueError, match="unknown agent"):
        render_agent_config("mystery-agent", POLICY)