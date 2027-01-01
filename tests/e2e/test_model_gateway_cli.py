"""E2E for the model-gateway CLI on fixture configs (no network, no user files)."""
from __future__ import annotations

import json
from pathlib import Path

from optimizer_platform.interfaces.cli.model_gateway import main

OPENCODE_JSON = json.dumps({
    "model": "local-192k/swift-seppia-192k",
    "provider": {
        "local-192k": {
            "options": {"baseURL": "http://127.0.0.1:19091/v1"},
            "models": {
                "swift-seppia-192k": {
                    "name": "Swift Seppia 192K",
                    "limit": {"context": 196608, "output": 16384},
                    "tool_call": True,
                },
            },
        },
    },
})

DSH_YAML = """\
llm-pi-ai:
  providers:
    local-192k:
      displayName: Local LLM - 192K
      api: openai-completions
      baseURL: http://127.0.0.1:19091/v1
      defaultContextWindow: 196608
      defaultMaxTokens: 4096
      models:
        - id: swift-seppia-192k
          name: Swift Seppia 192K
          contextWindow: 196608
          maxTokens: 4096
agent-default-model:
  provider: local-192k
  model: swift-seppia-192k
"""

HERMES_YAML = """\
model:
  provider: custom:local-192k
  default: swift-seppia-192k
  base_url: http://127.0.0.1:19091/v1
providers:
  local-192k:
    name: Local LLM-192K
    base_url: http://127.0.0.1:19091/v1
    extra_headers:
      X-Local-Context-Group: 192k
    discover_models: false
    models:
      swift-seppia-192k:
        context_length: 196608
fallback_providers: []
"""


def _configs(tmp_path: Path) -> list[str]:
    oc = tmp_path / "opencode.json"
    oc.write_text(OPENCODE_JSON, encoding="utf-8")
    dsh = tmp_path / "settings.yaml"
    dsh.write_text(DSH_YAML, encoding="utf-8")
    herm = tmp_path / "config.yaml"
    herm.write_text(HERMES_YAML, encoding="utf-8")
    # Isolate consumer-state defaults too: the host really has profiles,
    # a Desktop leveldb and a state.db, and this test is fixture-only.
    return ["--opencode-config", str(oc), "--dsh-config", str(dsh),
            "--hermes-config", str(herm),
            "--hermes-profiles-dir", str(tmp_path / "no-profiles"),
            "--hermes-desktop-dir", str(tmp_path / "no-leveldb"),
            "--hermes-state-db", str(tmp_path / "no-state.db"),
            "--no-network"]


def test_build_analyze_stage_apply_rollback_cycle(tmp_path: Path, capsys) -> None:
    base = _configs(tmp_path)
    out_dir = tmp_path / "out"

    code = main(["build", *base, "--output", str(out_dir / "registry.json")])
    assert code == 0
    registry = json.loads((out_dir / "registry.json").read_text(encoding="utf-8"))
    assert registry["entries"]
    assert len(registry["sources"]) == 3
    assert all(len(s["sha256"]) == 64 for s in registry["sources"])

    code = main(["analyze", *base, "--output", str(out_dir / "findings.json")])
    assert code == 0
    findings = json.loads((out_dir / "findings.json").read_text(encoding="utf-8"))
    assert findings["findings"] == []  # fixtures are consistent

    code = main(["stage", *base, "--output-dir", str(out_dir / "staging"),
                 "--timestamp", "t1"])
    assert code == 0
    assert (out_dir / "staging" / "dsh-settings-synced.yaml").is_file()
    assert (out_dir / "staging" / "hermes-config-synced.yaml").is_file()
    plan = json.loads((out_dir / "staging" / "sync-plan.json").read_text(encoding="utf-8"))
    assert {a["app"] for a in plan["actions"]} == {"dsh", "hermes"}

    # apply without --approve must refuse
    code = main(["apply", *base, "--app", "dsh", "--output-dir", str(out_dir / "staging")])
    assert code == 1
    assert (tmp_path / "settings.yaml").read_text(encoding="utf-8") == DSH_YAML

    # with --approve: backup + write
    code = main(["apply", *base, "--app", "dsh", "--approve",
                 "--output-dir", str(out_dir / "staging"), "--timestamp", "t1"])
    assert code == 0
    dsh_text = (tmp_path / "settings.yaml").read_text(encoding="utf-8")
    assert dsh_text != DSH_YAML
    backups = list(tmp_path.glob("settings.yaml.bak-model-gateway-*"))
    assert len(backups) == 1
    assert backups[0].read_text(encoding="utf-8") == DSH_YAML
    state = json.loads((out_dir / "staging" / "apply-state.json").read_text(encoding="utf-8"))
    assert state["dsh"]["backup"] == str(backups[0])

    # rollback restores byte-exact original
    code = main(["rollback", "--app", "dsh", "--output-dir", str(out_dir / "staging")])
    assert code == 0
    assert (tmp_path / "settings.yaml").read_text(encoding="utf-8") == DSH_YAML

    # second rollback without state refuses
    code = main(["rollback", "--app", "dsh", "--output-dir", str(out_dir / "staging")])
    assert code == 1


def test_matrix_command_emits_six_rows(tmp_path: Path) -> None:
    base = _configs(tmp_path)
    code = main(["matrix", *base, "--output", str(tmp_path / "matrix.json")])
    assert code == 0
    matrix = json.loads((tmp_path / "matrix.json").read_text(encoding="utf-8"))
    assert [row["target"] for row in matrix["rows"]] == [
        "swift-base", "swift-lora", "muse-base", "muse-adapter", "nano-base", "nano-adapter"]
    for row in matrix["rows"]:
        for cell in row["cells"].values():
            assert cell["status"] != "PASS"


def test_gpu_status_command_runs_and_reports(tmp_path: Path) -> None:
    code = main(["gpu-status", "--no-network"])
    assert code in (0, 1)  # verdict depends on the real host; shape is the contract