"""Slice 4 (RED first): sync plan — staging generation, backup, gated apply,
rollback, secret scan.  OpenCode is the canonical source and never rewritten."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from optimizer_platform.integrations.model_gateway.sources import (
    read_dsh_settings,
    read_hermes_config,
    read_opencode_config,
)
from optimizer_platform.modules.model_gateway.syncplan import (
    build_sync_plan,
    plan_for_app,
)

OPENCODE_JSON = json.dumps({
    "model": "local-192k/swift-seppia-192k",
    "provider": {
        "local-192k": {
            "options": {"baseURL": "http://127.0.0.1:19091/v1"},
            "models": {
                "swift-seppia-192k": {
                    "name": "Swift Qwen4 35B A3B Seppia  IQ3_XXS 192K",
                    "limit": {"context": 196608, "output": 16384},
                    "tool_call": True,
                },
                "muse-glimmer-192k": {
                    "name": "Muse Glimmer 1.5 30B ExLlamaV3  EXL3 2.5 192K",
                    "limit": {"context": 196608, "output": 8192},
                    "tool_call": True,
                },
            },
        },
    },
})

DSH_CURRENT = """\
ui-onboarding:
  welcomeNoticeVersion: 2026-08-13.1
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
locale:
  preference: en
"""

HERMES_CURRENT = """\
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
      only-old-model:
        context_length: 196608
fallback_providers: []
toolsets:
- hermes-cli
"""


@pytest.fixture()
def paths(tmp_path: Path) -> dict[str, Path]:
    oc = tmp_path / "opencode.json"
    oc.write_text(OPENCODE_JSON, encoding="utf-8")
    dsh = tmp_path / "settings.yaml"
    dsh.write_text(DSH_CURRENT, encoding="utf-8")
    herm = tmp_path / "config.yaml"
    herm.write_text(HERMES_CURRENT, encoding="utf-8")
    return {"opencode": oc, "dsh": dsh, "hermes": herm, "root": tmp_path}


def test_plan_covers_dsh_and_hermes_but_never_opencode(paths: dict[str, Path]) -> None:
    snaps = {
        "opencode": read_opencode_config(paths["opencode"]),
        "dsh": read_dsh_settings(paths["dsh"]),
        "hermes": read_hermes_config(paths["hermes"]),
    }
    plan = build_sync_plan(snaps, output_dir=paths["root"] / "staging", timestamp="20261231-080000")
    apps = {a.app for a in plan.actions}
    assert apps == {"dsh", "hermes"}


def test_dsh_staging_adds_missing_model_and_preserves_file_skeleton(paths: dict[str, Path]) -> None:
    snaps = {
        "opencode": read_opencode_config(paths["opencode"]),
        "dsh": read_dsh_settings(paths["dsh"]),
        "hermes": read_hermes_config(paths["hermes"]),
    }
    plan = build_sync_plan(snaps, output_dir=paths["root"] / "staging", timestamp="ts")
    action = plan_for_app(plan, "dsh")
    assert action is not None
    text = action.staging_path.read_text(encoding="utf-8")
    # both canonical models present
    assert "swift-seppia-192k" in text
    assert "muse-glimmer-192k" in text
    # surrounding user settings preserved byte-exactly outside the region
    assert text.startswith("ui-onboarding:\n  welcomeNoticeVersion: 2026-08-13.1\n")
    assert "agent-default-model:\n  provider: local-192k\n  model: swift-seppia-192k\n" in text
    assert "locale:\n  preference: en\n" in text
    assert action.added == ("muse-glimmer-192k",)
    assert action.removed == ()
    assert action.verify_command[0] == "dsh"
    assert "--dump-config" in action.verify_command


def test_hermes_staging_replaces_provider_models_and_keeps_headers(paths: dict[str, Path]) -> None:
    snaps = {
        "opencode": read_opencode_config(paths["opencode"]),
        "dsh": read_dsh_settings(paths["dsh"]),
        "hermes": read_hermes_config(paths["hermes"]),
    }
    plan = build_sync_plan(snaps, output_dir=paths["root"] / "staging", timestamp="ts")
    action = plan_for_app(plan, "hermes")
    assert action is not None
    text = action.staging_path.read_text(encoding="utf-8")
    assert "only-old-model" not in text
    assert "muse-glimmer-192k" in text
    assert "X-Local-Context-Group: 192k" in text
    assert "discover_models: false" in text
    # outside the providers region is untouched
    assert text.startswith("model:\n  provider: custom:local-192k\n")
    assert "fallback_providers: []\ntoolsets:\n- hermes-cli\n" in text
    assert action.added == ("muse-glimmer-192k",)
    assert action.removed == ("only-old-model",)


def test_apply_is_gated_and_backs_up_before_writing(paths: dict[str, Path]) -> None:
    snaps = {
        "opencode": read_opencode_config(paths["opencode"]),
        "dsh": read_dsh_settings(paths["dsh"]),
        "hermes": read_hermes_config(paths["hermes"]),
    }
    plan = build_sync_plan(snaps, output_dir=paths["root"] / "staging", timestamp="ts")
    action = plan_for_app(plan, "dsh")
    assert action is not None
    original = paths["dsh"].read_text(encoding="utf-8")
    refused = action.apply(approved=False)
    assert not refused.applied
    assert paths["dsh"].read_text(encoding="utf-8") == original  # untouched
    result = action.apply(approved=True)
    assert result.applied
    assert paths["dsh"].read_text(encoding="utf-8") == action.staging_path.read_text(encoding="utf-8")
    backup = Path(result.backup_path)
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == original
    # rollback restores the original bytes
    back = action.rollback()
    assert back.applied
    assert paths["dsh"].read_text(encoding="utf-8") == original


def test_generated_staging_contains_no_secret_material(paths: dict[str, Path]) -> None:
    p = paths["root"] / "config.yaml"
    p.write_text(HERMES_CURRENT.replace(
        "  local-192k:\n", "  local-192k:\n    api_key: " + "sk-live-" + "0" * 24 + "\n"), encoding="utf-8")
    snaps = {
        "opencode": read_opencode_config(paths["opencode"]),
        "dsh": read_dsh_settings(paths["dsh"]),
        "hermes": read_hermes_config(p),
    }
    plan = build_sync_plan(snaps, output_dir=paths["root"] / "staging", timestamp="ts")
    for action in plan.actions:
        from optimizer_platform.modules.model_gateway.domain import (
            contains_secret_material,
        )
        assert not contains_secret_material(action.staging_path.read_text(encoding="utf-8"))