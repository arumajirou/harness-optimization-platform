"""Slice 4b (RED first): sync must preserve non-gateway providers byte-wise
and append canonical groups missing from the app."""
from __future__ import annotations

from pathlib import Path

import yaml

from optimizer_platform.integrations.model_gateway.sources import (
    read_dsh_settings,
    read_hermes_config,
    read_opencode_config,
)
from optimizer_platform.modules.model_gateway.syncplan import build_sync_plan, plan_for_app

OPENCODE_JSON = """{
  "model": "local-192k/swift-seppia-192k",
  "provider": {
    "local-192k": {
      "options": {"baseURL": "http://127.0.0.1:19091/v1"},
      "models": {
        "swift-seppia-192k": {"name": "Swift 192K", "limit": {"context": 196608, "output": 16384}},
        "muse-glimmer-192k": {"name": "Muse 192K", "limit": {"context": 196608, "output": 8192}}
      }
    },
    "local-256k": {
      "options": {"baseURL": "http://127.0.0.1:19091/v1"},
      "models": {
        "nemo-256k": {"name": "Nano 256K", "limit": {"context": 262144, "output": 8192}}
      }
    }
  }
}"""

DSH_WITH_FOREIGN = """\
llm-pi-ai:
  providers:
    local-router:
      displayName: Unified Local LLM Router
      api: openai-completions
      baseURL: http://127.0.0.1:18081/v1
      models:
        - id: deepseekv4flash
          name: DeepSeek V4 Flash
          contextWindow: 65536
    local-192k:
      displayName: Local LLM - 192K
      api: openai-completions
      baseURL: http://127.0.0.1:19091/v1
      defaultContextWindow: 196608
      defaultMaxTokens: 4096
      models:
        - id: swift-seppia-192k
          name: Swift 192K
          contextWindow: 196608
          maxTokens: 4096
agent-default-model:
  provider: local-192k
  model: swift-seppia-192k
"""

HERMES_WITH_FOREIGN = """\
model:
  provider: custom:local-192k
  default: swift-seppia-192k
  base_url: http://127.0.0.1:19091/v1
providers:
  remote-provider:
    name: Remote
    base_url: https://remote.example.invalid/v1
    models:
      remote-model:
        context_length: 32768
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


def _plan(tmp_path: Path):  # noqa: ANN202
    oc = tmp_path / "opencode.json"
    oc.write_text(OPENCODE_JSON, encoding="utf-8")
    dsh = tmp_path / "settings.yaml"
    dsh.write_text(DSH_WITH_FOREIGN, encoding="utf-8")
    herm = tmp_path / "config.yaml"
    herm.write_text(HERMES_WITH_FOREIGN, encoding="utf-8")
    snaps = {
        "opencode": read_opencode_config(oc),
        "dsh": read_dsh_settings(dsh),
        "hermes": read_hermes_config(herm),
    }
    return build_sync_plan(snaps, output_dir=tmp_path / "staging", timestamp="ts")


def test_dsh_sync_preserves_foreign_provider_and_appends_new_group(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    action = plan_for_app(plan, "dsh")
    assert action is not None
    text = action.staging_path.read_text(encoding="utf-8")
    # foreign (non-gateway) provider preserved with its content
    assert "local-router:" in text
    assert "deepseekv4flash" in text
    assert "http://127.0.0.1:18081/v1" in text
    # gateway provider refreshed from canonical + new group appended
    assert "muse-glimmer-192k" in text
    assert "local-256k:" in text
    assert "nemo-256k" in text
    # file still valid YAML with the same top-level keys
    data = yaml.safe_load(text)
    assert set(data) == {"llm-pi-ai", "agent-default-model"}
    assert "local-router" in data["llm-pi-ai"]["providers"]


def test_hermes_sync_preserves_foreign_provider(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    action = plan_for_app(plan, "hermes")
    assert action is not None
    text = action.staging_path.read_text(encoding="utf-8")
    assert "remote-provider:" in text
    assert "remote-model" in text
    assert "https://remote.example.invalid/v1" in text
    assert "muse-glimmer-192k" in text
    data = yaml.safe_load(text)
    assert "remote-provider" in data["providers"]
    assert data["providers"]["local-192k"]["extra_headers"]["X-Local-Context-Group"] == "192k"