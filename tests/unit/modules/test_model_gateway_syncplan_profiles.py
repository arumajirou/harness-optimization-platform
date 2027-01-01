"""Slice 9 (RED first): profile-aware staging, valid-only canonical groups,
and default-selection repair.

The 2026-12 incident: the gateway sync rewrote only ``~/.hermes/config.yaml``
while every Hermes Desktop agent keeps ``~/.hermes/profiles/<name>/config.yaml``
with its own legacy registry, and machine-owned chunks could still expose
models the gateway no longer serves.  Staging must (a) cover every profile
with the same chunk-preservation rules, (b) propagate only model ids the
router catalog actually serves, and (c) repair defaults that cannot resolve
while preserving defaults that can.
"""
from __future__ import annotations

import json
from pathlib import Path

from optimizer_platform.integrations.model_gateway.sources import (
    read_dsh_settings,
    read_hermes_config,
    read_opencode_config,
    read_router_models,
)
from optimizer_platform.modules.model_gateway.syncplan import (
    build_sync_plan,
    plan_for_app,
)

GATEWAY = "http://127.0.0.1:19091/v1"

OPENCODE_JSON = json.dumps({
    "model": "local-192k/muse-y-192k",
    "provider": {
        "local-192k": {
            "options": {"baseURL": GATEWAY},
            "models": {
                "swift-seppia-192k": {
                    "name": "Swift Seppia 192K",
                    "limit": {"context": 196608, "output": 4096},
                },
                "stale-model": {
                    "name": "Stale Model",
                    "limit": {"context": 196608, "output": 4096},
                },
                "muse-y-192k": {
                    "name": "Muse Y 192K",
                    "limit": {"context": 196608, "output": 4096},
                },
            },
        },
        "swift-local": {
            "options": {"baseURL": GATEWAY},
            "models": {
                "stale-swift": {
                    "name": "Stale Swift",
                    "limit": {"context": 32768, "output": 4096},
                },
            },
        },
        "muse-local": {
            "options": {"baseURL": GATEWAY},
            "models": {
                "muse-glimmer-1.5-30b-exl3-2.5bpw": {
                    "name": "Muse Glimmer Stale",
                    "limit": {"context": 65536, "output": 4096},
                },
            },
        },
    },
})

ROUTER_PAYLOAD = json.dumps({"data": [
    {"id": "swift-seppia-192k", "status": {"value": "unloaded"}},
    {"id": "muse-y-192k", "status": {"value": "unloaded"}},
]})

HERMES_MAIN = """\
model:
  provider: local-192k
  default: swift-seppia-192k
  base_url: http://127.0.0.1:19091/v1
  context_length: 196608
  max_tokens: 4096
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
      stale-model:
        context_length: 196608
  swift-local:
    name: Local LLM-SWIFT-LOCAL
    base_url: http://127.0.0.1:19091/v1
    discover_models: false
    models:
      stale-swift:
        context_length: 32768
  external-guy:
    name: External
    base_url: http://127.0.0.1:18081/v1
    discover_models: false
    models:
      remote-thing:
        context_length: 8192
fallback_providers: []
"""

HERMES_PROFILE = """\
model:
  provider: custom
  default: ornith35b_apex_64k_s1
  api_mode: chat_completions
  max_tokens: 8192
  supports_vision: false
  context_length: 65536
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
      qwen36_27b_dflash:
        context_length: 65536
  beellama_local:
    name: BeeLlama Drafts
    base_url: http://127.0.0.1:17205/v1
    discover_models: false
    models:
      ornith-397b-dflash-beellama:
        context_length: 65536
  lmstudio:
    name: LM Studio
    base_url: http://127.0.0.1:1234/v1
    discover_models: false
    models: {}
toolsets:
  enabled:
    - web
"""

DSH_SETTINGS = """\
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
        - id: stale-model
          name: Stale Model
          contextWindow: 196608
          maxTokens: 4096
    ornith-local:
      displayName: Ornith 1.5 35B Agent64K
      api: openai-completions
      baseURL: http://127.0.0.1:18136/v1
      defaultContextWindow: 65536
      models:
        - id: ornith15-agent64k
          name: Ornith
          contextWindow: 65536
          maxTokens: 4096
agent-default-model:
  provider: local-192k
  model: swift-seppia-192k
locale:
  preference: en
"""

DSH_ALL_STALE_CHUNK = DSH_SETTINGS.replace(
    "    ornith-local:",
    """    muse-local:
      displayName: Local LLM - MUSE
      api: openai-completions
      baseURL: http://127.0.0.1:19091/v1
      defaultContextWindow: 131072
      models:
        - id: muse-glimmer-1.5-30b-exl3-2.5bpw
          name: Muse Glimmer Stale
          contextWindow: 65536
          maxTokens: 4096
    ornith-local:""",
)

DSH_DANGLING_DEFAULT = DSH_SETTINGS.replace(
    "agent-default-model:\n  provider: local-192k\n  model: swift-seppia-192k\n",
    "agent-default-model:\n  provider: ghost-provider\n  model: ghost-model\n",
)


def _snapshots(tmp_path: Path, *, dsh_text: str = DSH_SETTINGS,
               hermes_main_text: str = HERMES_MAIN) -> dict:
    def w(name: str, text: str) -> Path:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return path
    return {
        "opencode": read_opencode_config(w("opencode.json", OPENCODE_JSON)),
        "dsh": read_dsh_settings(w("settings.yaml", dsh_text)),
        "hermes": read_hermes_config(w("config.yaml", hermes_main_text)),
        "hermes:llm-orchestrator": read_hermes_config(
            w("profile.yaml", HERMES_PROFILE)),
        "router": read_router_models(f"{GATEWAY}/models",
                                     fetch=lambda _url: ROUTER_PAYLOAD),
    }


def _plan(tmp_path: Path, out_name: str = "staging", **kwargs):
    return build_sync_plan(
        _snapshots(tmp_path, **kwargs),
        output_dir=tmp_path / out_name,
        timestamp="20261231-120000",
    )


def test_plan_covers_main_and_profile_hermes(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    apps = sorted(a.app for a in plan.actions)
    assert apps == ["dsh", "hermes", "hermes:llm-orchestrator"]


def test_profile_staging_adds_valid_groups_and_preserves_legacy_chunks(
        tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    action = plan_for_app(plan, "hermes:llm-orchestrator")
    assert action is not None
    staged = action.staging_path.read_text(encoding="utf-8")
    # canonical group present with only the router-valid model
    assert "  local-192k:\n" in staged
    assert "swift-seppia-192k" in staged
    assert "stale-model" not in staged
    # empty valid-groups are not appended to configs that lack them
    assert "  swift-local:\n" not in staged
    # legacy chunks preserved byte-for-byte
    original = tmp_path / "profile.yaml"
    for provider_id in ("custom", "beellama_local", "lmstudio"):
        assert f"  {provider_id}:\n" in staged
    tail_start = staged.index("toolsets:")
    assert staged[tail_start:] == original.read_text()[original.read_text().index("toolsets:"):]
    # model-section scalars the sync must not touch
    for line in ("  api_mode: chat_completions\n", "  max_tokens: 8192\n",
                 "  supports_vision: false\n", "  api_key: local\n"):
        assert line in staged


def test_profile_dangling_default_is_repaired_deterministically(
        tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    action = plan_for_app(plan, "hermes:llm-orchestrator")
    staged = action.staging_path.read_text(encoding="utf-8")
    model_section = staged.split("providers:")[0]
    assert "  provider: local-192k\n" in model_section
    assert "  default: swift-seppia-192k\n" in model_section
    assert f"  base_url: {GATEWAY}\n" in model_section
    assert "  context_length: 196608\n" in model_section
    assert "ornith35b_apex_64k_s1" not in model_section
    assert action.default_fixed is True
    assert action.default_from == ("custom", "ornith35b_apex_64k_s1")
    assert action.default_to == ("local-192k", "swift-seppia-192k")


def test_valid_default_is_preserved_byte_identical(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    action = plan_for_app(plan, "hermes")
    staged = action.staging_path.read_text(encoding="utf-8")
    assert staged.startswith("model:\n  provider: local-192k\n  default: swift-seppia-192k\n")
    assert action.default_fixed is False
    assert action.default_from is None
    assert action.default_to is None


def test_repair_target_falls_back_to_opencode_default(tmp_path: Path) -> None:
    # main default points at a model that is registered nowhere, so the
    # deterministic target falls through to the opencode default (muse-y),
    # not the main default (ghost) and not the first-sorted group model.
    main = HERMES_MAIN.replace("  default: swift-seppia-192k\n",
                               "  default: ghost-default\n")
    plan = _plan(tmp_path, out_name="staging2", hermes_main_text=main)
    main_action = plan_for_app(plan, "hermes")
    assert main_action.default_fixed is True
    assert main_action.default_to == ("local-192k", "muse-y-192k")
    profile_action = plan_for_app(plan, "hermes:llm-orchestrator")
    assert profile_action.default_to == ("local-192k", "muse-y-192k")


def test_machine_owned_chunk_drops_stale_and_empties_cleanly(
        tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    action = plan_for_app(plan, "hermes")
    staged = action.staging_path.read_text(encoding="utf-8")
    assert "stale-model" not in staged
    assert "stale-swift" not in staged
    # swift-local group has no valid models: provider kept, models empty
    swift_chunk = staged.split("  swift-local:")[1].split("  external-guy:")[0]
    assert "models: {}" in swift_chunk
    # foreign chunk preserved byte-for-byte
    assert "remote-thing" in staged
    assert "http://127.0.0.1:18081/v1" in staged


def test_dsh_staging_valid_only_and_legacy_preserved(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    action = plan_for_app(plan, "dsh")
    staged = action.staging_path.read_text(encoding="utf-8")
    assert "stale-model" not in staged
    assert "ornith15-agent64k" in staged  # dead-port foreign provider kept
    assert "http://127.0.0.1:18136/v1" in staged
    assert action.default_fixed is False


def test_dsh_dangling_default_repaired(tmp_path: Path) -> None:
    plan = _plan(tmp_path, out_name="staging3", dsh_text=DSH_DANGLING_DEFAULT)
    action = plan_for_app(plan, "dsh")
    staged = action.staging_path.read_text(encoding="utf-8")
    assert "  provider: local-192k\n" in staged
    assert "  model: swift-seppia-192k\n" in staged
    assert "ghost-provider" not in staged
    assert action.default_fixed is True
    assert action.default_from == ("ghost-provider", "ghost-model")


def test_staged_files_stay_parseable(tmp_path: Path) -> None:
    import yaml
    plan = _plan(tmp_path)
    for action in plan.actions:
        data = yaml.safe_load(action.staging_path.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and data


def test_dsh_all_stale_machine_chunk_regenerates_empty(tmp_path: Path) -> None:
    # A machine-owned chunk whose every model is gone from the router catalog
    # must regenerate as ``models: []`` — not crash on an empty max().
    plan = _plan(tmp_path, out_name="staging4", dsh_text=DSH_ALL_STALE_CHUNK)
    action = plan_for_app(plan, "dsh")
    staged = action.staging_path.read_text(encoding="utf-8")
    chunk = staged.split("    muse-local:")[1].split("    ornith-local:")[0]
    assert "models: []" in chunk
    assert "muse-glimmer-1.5-30b-exl3-2.5bpw" not in chunk


def test_machine_chunk_preserves_unrecognized_user_scalars(tmp_path: Path) -> None:
    # Hermes records the GUI's per-provider pick as ``default_model`` inside
    # the provider chunk; regenerating the chunk must not drop it (or any
    # other user scalar), only the machine-owned keys are rewritten.
    main = HERMES_MAIN.replace(
        """      stale-model:
        context_length: 196608
  swift-local:""",
        """      stale-model:
        context_length: 196608
    default_model: muse-y-192k
  swift-local:""",
    )
    assert "default_model: muse-y-192k" in main
    plan = _plan(tmp_path, out_name="staging5", hermes_main_text=main)
    action = plan_for_app(plan, "hermes")
    staged = action.staging_path.read_text(encoding="utf-8")
    assert "    default_model: muse-y-192k\n" in staged
