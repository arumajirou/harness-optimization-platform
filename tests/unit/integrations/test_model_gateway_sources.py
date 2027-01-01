"""Slice 2 (RED first): source readers normalize opencode/DSH/Hermes configs
and router metadata into registry entries with source hashes."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from optimizer_platform.integrations.model_gateway.sources import (
    AppSnapshot,
    read_dsh_settings,
    read_hermes_config,
    read_opencode_config,
    read_router_models,
)
from optimizer_platform.modules.model_gateway.domain import Availability, SourceKind

OPENCODE_JSON = json.dumps({
    "model": "local-512k/swift-x-512k",
    "provider": {
        "local-512k": {
            "options": {"baseURL": "http://127.0.0.1:19091/v1"},
            "models": {
                "swift-x-512k": {
                    "name": "Swift X 512K",
                    "limit": {"context": 524288, "output": 16384},
                    "tool_call": True,
                },
                "no-tools-512k": {
                    "name": "No tools",
                    "limit": {"context": 524288, "output": 8192},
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
        - id: muse-glimmer-192k
          name: Muse 192K
agent-default-model:
  provider: local-192k
  model: swift-seppia-192k
"""

HERMES_YAML = """\
model:
  provider: custom:local-192k
  default: swift-seppia-192k
  api_mode: chat_completions
  max_tokens: 4096
  base_url: http://127.0.0.1:19091/v1
  context_length: 196608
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
      nemo-192k:
        context_length: 196608
fallback_providers: []
"""


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_read_opencode_config(tmp_path: Path) -> None:
    path = _write(tmp_path, "opencode.json", OPENCODE_JSON)
    snap = read_opencode_config(path)
    assert snap.app is SourceKind.OPENCODE
    assert snap.default_model == ("local-512k", "swift-x-512k")
    by_id = {e.model_id: e for e in snap.entries}
    assert by_id["swift-x-512k"].context_length == 524288
    assert by_id["swift-x-512k"].max_output_tokens == 16384
    assert by_id["swift-x-512k"].tool_call_support is True
    assert by_id["no-tools-512k"].tool_call_support is False
    assert by_id["swift-x-512k"].base_url == "http://127.0.0.1:19091/v1"
    assert snap.source_sha256 == hashlib.sha256(OPENCODE_JSON.encode()).hexdigest()
    assert all(e.source is SourceKind.OPENCODE for e in snap.entries)
    assert all(e.availability is Availability.REGISTERED for e in snap.entries)


def test_read_dsh_settings(tmp_path: Path) -> None:
    path = _write(tmp_path, "settings.yaml", DSH_YAML)
    snap = read_dsh_settings(path)
    assert snap.app is SourceKind.DSH
    assert snap.default_model == ("local-192k", "swift-seppia-192k")
    by_id = {e.model_id: e for e in snap.entries}
    assert by_id["swift-seppia-192k"].context_length == 196608
    assert by_id["swift-seppia-192k"].max_output_tokens == 4096
    # missing maxTokens falls back to provider defaultMaxTokens
    assert by_id["muse-glimmer-192k"].max_output_tokens == 4096
    assert by_id["swift-seppia-192k"].api_protocol == "openai-completions"


def test_read_hermes_config(tmp_path: Path) -> None:
    path = _write(tmp_path, "config.yaml", HERMES_YAML)
    snap = read_hermes_config(path)
    assert snap.app is SourceKind.HERMES
    assert snap.default_model == ("local-192k", "swift-seppia-192k")
    by_id = {e.model_id: e for e in snap.entries}
    assert by_id["nemo-192k"].context_length == 196608
    assert len(by_id) == 2


def test_reader_records_source_hash_and_rejects_missing_file(tmp_path: Path) -> None:
    snap = read_opencode_config(_write(tmp_path, "o.json", OPENCODE_JSON))
    assert len(snap.source_sha256) == 64
    with pytest.raises(FileNotFoundError):
        read_dsh_settings(tmp_path / "nope.yaml")


def test_read_router_models_with_injected_fetch() -> None:
    payload = json.dumps({"data": [
        {"id": "swift-x-512k", "status": {"value": "loaded"}},
        {"id": "nemo-512k", "status": {"value": "unloaded"}},
    ]})
    seen: list[str] = []

    def fetch(url: str) -> str:
        seen.append(url)
        return payload

    snap = read_router_models("http://127.0.0.1:19091/v1/models", fetch=fetch)
    assert seen == ["http://127.0.0.1:19091/v1/models"]
    by_id = {e.model_id: e for e in snap.entries}
    assert by_id["swift-x-512k"].availability is Availability.LOADED
    assert by_id["nemo-512k"].availability is Availability.REGISTERED
    assert all(e.source is SourceKind.ROUTER for e in snap.entries)
    assert isinstance(snap, AppSnapshot)


def test_router_snapshot_handles_bad_json() -> None:
    def fetch(url: str) -> str:
        return "not json"

    with pytest.raises(ValueError, match="router"):
        read_router_models("http://x/v1/models", fetch=fetch)