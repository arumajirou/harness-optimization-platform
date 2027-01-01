"""E2E (slice 10, RED first): profile-aware CLI, consumer-state reporting.

Covers the Hermes Desktop agent fleet: ``~/.hermes/profiles/<name>/config.yaml``
staging/apply/rollback through the same gated machinery as the main config,
plus the read-only ``desktop-state`` command over the leveldb composer pick
and the state.db session bindings.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from optimizer_platform.interfaces.cli.model_gateway import main

GATEWAY = "http://127.0.0.1:19091/v1"

OPENCODE_JSON = json.dumps({
    "model": "local-192k/swift-seppia-192k",
    "provider": {
        "local-192k": {
            "options": {"baseURL": GATEWAY},
            "models": {
                "swift-seppia-192k": {
                    "name": "Swift Seppia 192K",
                    "limit": {"context": 196608, "output": 4096},
                },
            },
        },
    },
})

HERMES_MAIN = """\
model:
  provider: local-192k
  default: swift-seppia-192k
  base_url: http://127.0.0.1:19091/v1
  context_length: 196608
providers:
  local-192k:
    name: Local LLM-192K
    base_url: http://127.0.0.1:19091/v1
    discover_models: false
    models:
      swift-seppia-192k:
        context_length: 196608
"""

HERMES_PROFILE = """\
model:
  provider: custom
  default: ornith35b_apex_64k_s1
  api_mode: chat_completions
  max_tokens: 8192
  base_url: http://127.0.0.1:59999/v1
  api_key: local
providers:
  custom:
    name: BeeLlama Local
    base_url: http://127.0.0.1:17200/v1
    discover_models: false
    models:
      ornith35b_mtp:
        context_length: 65536
toolsets:
  enabled:
    - web
"""


def _leveldb_value(text: str) -> bytes:
    encoded = text.encode("utf-8")
    return bytes([1 + len(encoded)]) + b"\x01" + encoded


def _fixtures(tmp_path: Path) -> list[str]:
    (tmp_path / "opencode.json").write_text(OPENCODE_JSON, encoding="utf-8")
    (tmp_path / "config.yaml").write_text(HERMES_MAIN, encoding="utf-8")
    profiles = tmp_path / "profiles"
    orchestrator = profiles / "llm-orchestrator"
    orchestrator.mkdir(parents=True)
    (orchestrator / "config.yaml").write_text(HERMES_PROFILE, encoding="utf-8")
    desktop = tmp_path / "leveldb"
    desktop.mkdir()
    (desktop / "000001.log").write_bytes(
        b"\x00\x01hermes.desktop.composer.provider" + _leveldb_value("ornith15-agent64k")
        + b"\x00\x01hermes.desktop.composer.model" + _leveldb_value("ornith15-agent64k"))
    db = tmp_path / "state.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (id TEXT, model TEXT, model_config TEXT,"
                " archived INTEGER, profile_name TEXT)")
    con.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?)", (
        "20260829_000344_20933b", "ornith15-agent64k",
        json.dumps({"model": "ornith15-agent64k", "provider": "ornith15-agent64k"}),
        0, "default"))
    con.commit()
    con.close()
    return ["--opencode-config", str(tmp_path / "opencode.json"),
            "--hermes-config", str(tmp_path / "config.yaml"),
            "--dsh-config", str(tmp_path / "missing-dsh.yaml"),
            "--hermes-profiles-dir", str(profiles),
            "--hermes-desktop-dir", str(desktop),
            "--hermes-state-db", str(db),
            "--no-network"]


def test_analyze_reports_profile_and_consumer_findings(tmp_path: Path, capsys) -> None:
    code = main(["analyze", *_fixtures(tmp_path),
                 "--output", str(tmp_path / "findings.json")])
    assert code == 0
    findings = json.loads((tmp_path / "findings.json").read_text(encoding="utf-8"))
    kinds = {(f["kind"], f["app"]) for f in findings["findings"]}
    assert ("DEFAULT_MODEL_UNREGISTERED", "hermes:llm-orchestrator") in kinds
    assert ("DESKTOP_STALE_PICK", "hermes") in kinds
    assert ("UNRESOLVABLE_SESSION", "hermes") in kinds


def test_stage_covers_profiles_with_default_fix(tmp_path: Path) -> None:
    out = tmp_path / "staging"
    code = main(["stage", *_fixtures(tmp_path), "--output-dir", str(out),
                 "--timestamp", "t1"])
    assert code == 0
    plan = json.loads((out / "sync-plan.json").read_text(encoding="utf-8"))
    apps = {a["app"]: a for a in plan["actions"]}
    assert "hermes:llm-orchestrator" in apps
    assert apps["hermes:llm-orchestrator"]["default_fixed"] is True
    assert (out / "hermes-llm-orchestrator-config-synced.yaml").is_file()
    assert sorted(plan["agents"]) == ["hermes", "hermes:llm-orchestrator"]


def test_apply_and_rollback_profile_app(tmp_path: Path) -> None:
    base = _fixtures(tmp_path)
    out = tmp_path / "staging"
    profile_cfg = tmp_path / "profiles" / "llm-orchestrator" / "config.yaml"
    original = profile_cfg.read_text(encoding="utf-8")
    main(["stage", *base, "--output-dir", str(out), "--timestamp", "t1"])
    # refused without approval
    code = main(["apply", *base, "--app", "hermes:llm-orchestrator",
                 "--output-dir", str(out)])
    assert code == 1
    assert profile_cfg.read_text(encoding="utf-8") == original
    # applied with approval
    code = main(["apply", *base, "--app", "hermes:llm-orchestrator", "--approve",
                 "--output-dir", str(out), "--timestamp", "t1"])
    assert code == 0
    updated = profile_cfg.read_text(encoding="utf-8")
    assert "ornith35b_apex_64k_s1" not in updated
    assert "  provider: local-192k\n" in updated
    assert "toolsets:" in updated  # rest of the agent config intact
    backups = list((tmp_path / "profiles" / "llm-orchestrator").glob(
        "config.yaml.bak-model-gateway-*"))
    assert len(backups) == 1
    # rollback restores byte-exact original
    code = main(["rollback", "--app", "hermes:llm-orchestrator",
                 "--output-dir", str(out)])
    assert code == 0
    assert profile_cfg.read_text(encoding="utf-8") == original


def test_desktop_state_reports_fleet(tmp_path: Path, capsys) -> None:
    code = main(["desktop-state", *_fixtures(tmp_path)])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    agents = {a["app"]: a for a in report["agents"]}
    assert set(agents) == {"hermes", "hermes:llm-orchestrator"}
    assert agents["hermes"]["default_resolvable"] is True
    orchestrator = agents["hermes:llm-orchestrator"]
    assert orchestrator["default_resolvable"] is False
    assert orchestrator["default"] == ["custom", "ornith35b_apex_64k_s1"]
    assert report["desktop_selection"]["provider"] == "ornith15-agent64k"
    assert report["desktop_selection"]["stale"] is True
    assert report["sessions"]["total"] == 1
    assert report["sessions"]["unresolvable"] == 1
    assert report["liveness"] is None  # --no-network: never probed


def test_build_registry_covers_family_sources_only(tmp_path: Path) -> None:
    out = tmp_path / "registry.json"
    code = main(["build", *_fixtures(tmp_path), "--output", str(out)])
    assert code == 0
    registry = json.loads(out.read_text(encoding="utf-8"))
    # profile snapshots mirror the family catalog; they must not duplicate
    # registry entries (hermes = main config only: 1 model)
    hermes_entries = [e for e in registry["entries"] if e["source"] == "hermes"]
    assert len(hermes_entries) == 1
    assert hermes_entries[0]["model_id"] == "swift-seppia-192k"
    paths = {s["path"] for s in registry["sources"]}
    # provenance still records every file that was read
    assert any("llm-orchestrator" in p for p in paths)


def test_stage_agent_default_override_and_validation(tmp_path: Path) -> None:
    base = _fixtures(tmp_path)
    out = tmp_path / "staging-override"
    code = main(["stage", *base, "--output-dir", str(out), "--timestamp", "t9",
                 "--agent-default", "llm-orchestrator=local-192k/swift-seppia-192k"])
    assert code == 0
    plan = json.loads((out / "sync-plan.json").read_text(encoding="utf-8"))
    action = next(a for a in plan["actions"] if a["app"] == "hermes:llm-orchestrator")
    assert action["default_fixed"] is True
    assert action["default_to"] == ["local-192k", "swift-seppia-192k"]
    staged = (out / "hermes-llm-orchestrator-config-synced.yaml").read_text(encoding="utf-8")
    assert "  default: swift-seppia-192k\n" in staged.split("providers:")[0]
    # unknown profile is rejected with a clear error
    with pytest.raises(ValueError, match="no-such-profile"):
        main(["stage", *base, "--output-dir", str(out / "x"), "--timestamp", "t10",
              "--agent-default", "no-such-profile=local-192k/swift-seppia-192k"])
    # malformed pair is rejected
    with pytest.raises(ValueError, match="name=provider/model"):
        main(["stage", *base, "--output-dir", str(out / "y"), "--timestamp", "t11",
              "--agent-default", "llm-orchestrator-swift-seppia-192k"])
