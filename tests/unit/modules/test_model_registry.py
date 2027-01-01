"""CPU-only unit tests for the runtime Model Registry (runtime hardening Task 1)."""

import pytest

from optimizer_platform.modules.operations.model_registry import (
    AdapterEntry,
    ModelEntry,
    ModelRegistry,
    RegistryError,
)


def _entry(**overrides) -> ModelEntry:
    fields = {"name": "qwen4", "sha256": "a" * 64, "vram_mib": 8192, "startup_timeout_seconds": 120.0}
    fields.update(overrides)
    return ModelEntry(**fields)


def test_register_and_get():
    reg = ModelRegistry()
    entry = _entry()
    reg.register(entry)
    assert reg.get("qwen4") == entry
    assert reg.get("missing") is None
    assert reg.list() == (entry,)


def test_duplicate_name_rejected():
    reg = ModelRegistry()
    reg.register(_entry())
    with pytest.raises(RegistryError):
        reg.register(_entry(sha256="b" * 64))


@pytest.mark.parametrize(
    "kwargs",
    [
        {"sha256": ""},
        {"vram_mib": 0},
        {"vram_mib": -1},
        {"startup_timeout_seconds": 0},
        {"name": ""},
    ],
)
def test_invalid_entry_rejected(kwargs):
    reg = ModelRegistry()
    with pytest.raises(RegistryError):
        reg.register(_entry(**kwargs))


def test_verify_sha():
    reg = ModelRegistry()
    reg.register(_entry(sha256="c" * 64))
    assert reg.verify("qwen4", "c" * 64) is True
    assert reg.verify("qwen4", "d" * 64) is False
    assert reg.verify("missing", "c" * 64) is False


def test_adapter_conflict_detected():
    reg = ModelRegistry()
    reg.register(
        ModelEntry(
            name="qwen4",
            sha256="a" * 64,
            vram_mib=8192,
            startup_timeout_seconds=60.0,
            adapters=(AdapterEntry(name="lora-x", sha256="e" * 64),),
        )
    )
    reg.register(
        ModelEntry(
            name="qwen4-v2",
            sha256="b" * 64,
            vram_mib=8192,
            startup_timeout_seconds=60.0,
            adapters=(AdapterEntry(name="lora-x", sha256="f" * 64),),
        )
    )
    conflicts = reg.adapter_conflicts()
    assert sorted(conflicts) == [("qwen4", "qwen4-v2", "lora-x")]
    # same adapter name + same sha across models is not a conflict
    reg2 = ModelRegistry()
    reg2.register(
        ModelEntry(
            name="m1",
            sha256="a" * 64,
            vram_mib=1,
            startup_timeout_seconds=1.0,
            adapters=(AdapterEntry(name="shared", sha256="e" * 64),),
        )
    )
    reg2.register(
        ModelEntry(
            name="m2",
            sha256="b" * 64,
            vram_mib=1,
            startup_timeout_seconds=1.0,
            adapters=(AdapterEntry(name="shared", sha256="e" * 64),),
        )
    )
    assert reg2.adapter_conflicts() == []
