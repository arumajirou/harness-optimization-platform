"""Slice 12 (RED first): gateway non-canonical chunk validation, post-sync
default evaluation, and per-agent default overrides.

The two partially-synced profiles (desktop-harness-candidate,
qwen38-exl3-e2e) keep a machine-era ``custom`` provider chunk pointing at
the gateway with base-name model ids the router no longer serves — plus a
default bound to one of them (``swift-local/swift-eval``).  Staging must
validate those ids against the router catalog, keep the provider and its
user scalars, and only then judge the default against the POST-sync
registry.  ``--agent-default`` lets role assignments override profile
defaults deterministically, rejecting unknown providers/models.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from optimizer_platform.integrations.model_gateway.sources import (
    read_hermes_config,
    read_opencode_config,
    read_router_models,
)
from optimizer_platform.modules.model_gateway.syncplan import (
    build_sync_plan,
    plan_for_app,
)

GATEWAY = "http://127.0.0.1:19091/v1"

OPENCODE_JSON = __import__("json").dumps({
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

ROUTER_PAYLOAD = __import__("json").dumps({"data": [
    {"id": "swift-seppia-192k", "status": {"value": "unloaded"}},
    {"id": "qwen4-35b-a3b-nvfp4-basalt-256k", "status": {"value": "unloaded"}},
]})

HERMES_PROFILE_STALE_CHUNK = """\
model:
  provider: custom
  default: swift-local/swift-eval
  base_url: http://127.0.0.1:19091/v1
providers:
  custom:
    name: Legacy Gateway Chunk
    base_url: http://127.0.0.1:19091/v1
    discover_models: false
    default_model: swift-local/swift-eval
    models:
      swift-local/swift-eval:
        context_length: 32768
      qwen4-35b-a3b-nvfp4-basalt-256k:
        context_length: 262144
      gone-model-192k:
        context_length: 196608
"""


def _snapshots(tmp_path: Path):
    def w(name: str, text: str) -> Path:
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        return path
    return {
        "opencode": read_opencode_config(w("opencode.json", OPENCODE_JSON)),
        "hermes": read_hermes_config(w("config.yaml", """\
model:
  provider: local-192k
  default: swift-seppia-192k
  base_url: http://127.0.0.1:19091/v1
providers:
  local-192k:
    name: Local LLM-192K
    base_url: http://127.0.0.1:19091/v1
    discover_models: false
    models:
      swift-seppia-192k:
        context_length: 196608
""")),
        "hermes:qwen38-exl3-e2e": read_hermes_config(
            w("profile.yaml", HERMES_PROFILE_STALE_CHUNK)),
        "router": read_router_models(f"{GATEWAY}/models",
                                      fetch=lambda _u: ROUTER_PAYLOAD),
    }


def _stage(tmp_path: Path, out: str = "s", **kwargs):
    return build_sync_plan(_snapshots(tmp_path), output_dir=tmp_path / out,
                           timestamp="t1", **kwargs)


def test_gateway_noncanonical_chunk_validates_ids(tmp_path: Path) -> None:
    plan = _stage(tmp_path)
    action = plan_for_app(plan, "hermes:qwen38-exl3-e2e")
    staged = action.staging_path.read_text(encoding="utf-8")
    chunk = staged.split("  custom:")[1].split("local-192k:")[0]
    # router-valid id kept, stale id dropped, provider + user scalars kept
    assert "qwen4-35b-a3b-nvfp4-basalt-256k" in chunk
    assert "swift-local/swift-eval" not in chunk
    assert "gone-model-192k" not in chunk
    assert "name: Legacy Gateway Chunk" in chunk


def test_default_judged_post_sync_repairs_stale_bound_default(
        tmp_path: Path) -> None:
    # swift-local/swift-eval resolves against the PRE-sync chunk but the id
    # is filtered out by the router validation -> default must be repaired.
    plan = _stage(tmp_path)
    action = plan_for_app(plan, "hermes:qwen38-exl3-e2e")
    staged = action.staging_path.read_text(encoding="utf-8")
    model_section = staged.split("providers:")[0]
    assert "swift-local/swift-eval" not in model_section
    assert action.default_fixed is True
    # deterministic target: main default (local-192k/swift-seppia-192k)
    assert action.default_to == ("local-192k", "swift-seppia-192k")


def test_no_router_leaves_gateway_noncanonical_untouched(tmp_path: Path) -> None:
    snaps = _snapshots(tmp_path)
    snaps.pop("router")
    plan = build_sync_plan(snaps, output_dir=tmp_path / "s2", timestamp="t1")
    action = plan_for_app(plan, "hermes:qwen38-exl3-e2e")
    staged = action.staging_path.read_text(encoding="utf-8")
    assert "gone-model-192k" in staged  # unverifiable -> preserved
    assert action.default_fixed is False


def test_agent_default_override_applies_and_validates(tmp_path: Path) -> None:
    plan = _stage(tmp_path, out="s3",
                  agent_defaults={"qwen38-exl3-e2e": ("local-192k", "swift-seppia-192k")})
    action = plan_for_app(plan, "hermes:qwen38-exl3-e2e")
    staged = action.staging_path.read_text(encoding="utf-8")
    model_section = staged.split("providers:")[0]
    assert "  provider: local-192k\n" in model_section
    assert "  default: swift-seppia-192k\n" in model_section
    assert action.default_fixed is True


def test_agent_default_override_rejects_unknown_provider(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ghost-provider"):
        _stage(tmp_path, out="s4",
               agent_defaults={"qwen38-exl3-e2e": ("ghost-provider", "x")})


def test_agent_default_override_rejects_unknown_model(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="ghost-model"):
        _stage(tmp_path, out="s5",
               agent_defaults={"qwen38-exl3-e2e": ("local-192k", "ghost-model")})


def test_agent_default_override_unknown_profile_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no-such-profile"):
        _stage(tmp_path, out="s6",
               agent_defaults={"no-such-profile": ("local-192k", "swift-seppia-192k")})
