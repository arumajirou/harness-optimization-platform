"""Slice 1 (RED first): canonical model registry domain — identity, auth
references, duplicates, determinism, secret scanning."""
from __future__ import annotations

import pytest

from optimizer_platform.modules.model_gateway.domain import (
    Availability,
    ModelEntry,
    Registry,
    SourceKind,
    VerificationStatus,
    contains_secret_material,
)


def make_entry(**overrides: object) -> ModelEntry:
    base = {
        "provider_id": "local-512k",
        "model_id": "swift-qwen4-35b-a3b-nvfp4-basalt-512k",
        "display_name": "Swift-Qwen4-35B-A3B-NVFP4 512K",
        "base_url": "http://127.0.0.1:19091/v1",
        "api_protocol": "openai-completions",
        "context_length": 524288,
        "max_output_tokens": 16384,
        "modalities": ("text",),
        "tool_call_support": True,
        "reasoning_support": False,
        "reasoning_effort_options": (),
        "quantization": "NVFP4",
        "runtime": "Basalt",
        "adapter_id": None,
        "adapter_applied": None,
        "authentication_reference": "env:OPENAI_API_KEY",
        "availability": Availability.REGISTERED,
        "verification_status": VerificationStatus.UNVERIFIED,
        "source": SourceKind.OPENCODE,
    }
    base.update(overrides)
    return ModelEntry(**base)  # type: ignore[arg-type]


def test_entry_requires_identity_and_endpoint() -> None:
    with pytest.raises(ValueError, match="model_id"):
        make_entry(model_id="")
    with pytest.raises(ValueError, match="base_url"):
        make_entry(base_url="")
    with pytest.raises(ValueError, match="provider_id"):
        make_entry(provider_id="")


def test_entry_rejects_secret_looking_auth_reference() -> None:
    with pytest.raises(ValueError):
        make_entry(authentication_reference="sk-live-0123456789abcdef")
    # references are allowed, values are not
    make_entry(authentication_reference="env:LOCAL_OPENAI_API_KEY")
    make_entry(authentication_reference="header:X-Local-Context-Group")
    make_entry(authentication_reference=None)


def test_entry_rejects_bad_enums_and_limits() -> None:
    with pytest.raises(ValueError):
        make_entry(context_length=0)
    with pytest.raises(ValueError):
        make_entry(max_output_tokens=-1)
    with pytest.raises(ValueError):
        make_entry(availability="loaded-ish")  # type: ignore[arg-type]


def test_registry_rejects_duplicate_model_id_within_one_source() -> None:
    reg = Registry(entries=[make_entry()])
    with pytest.raises(ValueError, match="duplicate"):
        Registry(entries=[make_entry(), make_entry()])
    assert len(reg.entries) == 1


def test_registry_allows_same_model_id_across_sources() -> None:
    reg = Registry(entries=[
        make_entry(),
        make_entry(source=SourceKind.ROUTER),
    ])
    assert len(reg.entries) == 2


def test_registry_json_is_deterministic_and_hash_stable() -> None:
    a = Registry(entries=[make_entry(), make_entry(model_id="b", source=SourceKind.DSH)])
    b = Registry(entries=[make_entry(model_id="b", source=SourceKind.DSH), make_entry()])
    assert a.to_json() == b.to_json()
    assert a.canonical_hash() == b.canonical_hash()


def test_registry_records_source_hashes() -> None:
    reg = Registry(
        entries=[make_entry()],
        sources=({"path": "/x/opencode.json", "sha256": "ab" * 32},),
    )
    assert reg.sources[0]["sha256"] == "ab" * 32
    assert "ab" * 32 in reg.to_json()


def test_contains_secret_material_detects_common_shapes() -> None:
    assert contains_secret_material("api_key = sk-ant-1234567890")
    assert contains_secret_material("Authorization: Bearer abcdefghijklmnop")
    assert contains_secret_material("ghp_" + "a" * 36)
    assert contains_secret_material("AKIA" + "A" * 16)
    assert not contains_secret_material("model_id=swift-qwen4-35b-a3b, base_url=http://127.0.0.1:19091/v1")
    assert not contains_secret_material("env:LOCAL_OPENAI_API_KEY header:X-Local-Context-Group")