"""J-06 regression: model identity fingerprints must gate alias registration
and resolution (judge: "supervisor 内 register_alias/register_model_fingerprint
参照 0件" — the registry only validated names; the ResidencyController
alias/fingerprint fail-closed path was never wired).

An alias is rejected when ANY effective configuration differs: base model,
quantization, context, KV, adapter hashes, adapter scale, speculative
decoding, engine arguments. Backward compatibility: legacy entries/configs
without the new fields keep working (defaults), and migration is non-
destructive. CPU-only.
"""

import pytest
from test_runtime_supervisor import FakeClock, FakeSystemd

from optimizer_platform.modules.operations.model_registry import (
    AdapterEntry,
    ModelEntry,
    ModelRegistry,
    RegistryError,
)
from optimizer_platform.modules.operations.model_residency import AliasMismatch
from optimizer_platform.modules.operations.runtime_state import (
    LifecycleState,
    RuntimeStateStore,
)
from optimizer_platform.modules.operations.runtime_supervisor import RuntimeSupervisor

BASE = {"name": "qwen4", "sha256": "a" * 64, "vram_mib": 8192, "startup_timeout_seconds": 60.0}


def _entry(**overrides):
    fields = dict(BASE)
    fields.update(overrides)
    return ModelEntry(**fields)


def _registry_with_pair(**alias_overrides):
    """Canonical qwen4 + an alias-candidate entry named qwen4-lite."""
    reg = ModelRegistry()
    reg.register(_entry())
    reg.register(_entry(name="qwen4-lite", **alias_overrides))
    return reg


# -- fingerprint covers every effective-configuration dimension --

@pytest.mark.parametrize(
    "diff",
    [
        {"sha256": "b" * 64},                      # base model
        {"quantization": "q8"},                    # quantization
        {"context_tokens": 8192},                  # context
        {"kv_cache": "fp8"},                       # KV
        {"adapters": (AdapterEntry("lora-x", "c" * 64, scale=2.0),)},   # adapter scale
        {"adapters": (AdapterEntry("lora-y", "d" * 64, scale=1.0),)},   # adapter hash+name
        {"speculative_decoding": "eagle3"},        # speculative decoding
        {"engine_args": ("--batch-size", "8")},    # engine arguments
    ],
)
def test_fingerprint_detects_every_config_difference(diff):
    canonical = _entry().effective_fingerprint()
    variant = _entry(**diff).effective_fingerprint()
    assert variant != canonical


def test_fingerprint_stable_for_identical_config():
    assert _entry().effective_fingerprint() == _entry().effective_fingerprint()
    a = _entry(adapters=(AdapterEntry("x", "c" * 64), AdapterEntry("y", "d" * 64)))
    b = _entry(adapters=(AdapterEntry("x", "c" * 64), AdapterEntry("y", "d" * 64)))
    assert a.effective_fingerprint() == b.effective_fingerprint()


# -- alias registration rejects differing effective configuration --

@pytest.mark.parametrize(
    "diff",
    [
        {"sha256": "b" * 64},
        {"quantization": "q8"},
        {"context_tokens": 8192},
        {"kv_cache": "fp8"},
        {"adapters": (AdapterEntry("lora-x", "c" * 64, scale=2.0),)},
        {"adapters": (AdapterEntry("lora-y", "d" * 64, scale=1.0),)},
        {"speculative_decoding": "eagle3"},
        {"engine_args": ("--batch-size", "8")},
    ],
)
def test_alias_rejected_when_effective_config_differs(diff):
    reg = _registry_with_pair(**diff)
    with pytest.raises(RegistryError):
        reg.register_alias("qwen4-lite", "qwen4")


def test_alias_with_identical_config_accepted_and_resolved():
    reg = _registry_with_pair()  # qwen4-lite carries the identical config
    reg.register_alias("qwen4-lite", "qwen4")
    assert reg.resolve_alias("qwen4-lite") == "qwen4"
    # chains resolve through to the final canonical entry
    reg.register_alias("qwen4-lite2", "qwen4-lite")
    assert reg.resolve_alias("qwen4-lite2") == "qwen4"


def test_alias_target_must_be_registered():
    reg = ModelRegistry()
    reg.register(_entry())
    with pytest.raises(RegistryError):
        reg.register_alias("x", "ghost")


def test_alias_conflict_rejected():
    reg = _registry_with_pair()
    reg.register(_entry(name="other", sha256="b" * 64))
    reg.register_alias("qwen4-lite", "qwen4")
    with pytest.raises(RegistryError):
        reg.register_alias("qwen4-lite", "other")


# -- backward compatibility: legacy entries keep working --

def test_legacy_entry_without_new_fields():
    legacy = ModelEntry(
        name="legacy-model", sha256="e" * 64, vram_mib=1024, startup_timeout_seconds=5.0
    )
    reg = ModelRegistry()
    reg.register(legacy)
    fp = legacy.effective_fingerprint()
    assert len(fp) == 64
    # legacy alias (no own config) inherits the canonical identity
    reg.register_alias("legacy-alias", "legacy-model")
    assert reg.resolve_alias("legacy-alias") == "legacy-model"
    # a new-style entry differing only via the new fields is a real difference
    reg2 = ModelRegistry()
    reg2.register(legacy)
    reg2.register(_entry(name="new-model", quantization="q4"))
    assert _entry(name="x", quantization="q4").effective_fingerprint() != legacy.effective_fingerprint()


def test_adapter_scale_default_is_one():
    assert AdapterEntry("x", "c" * 64).scale == 1.0


# -- supervisor wires registry fingerprints into the controller fail-closed path --

def _supervisor(tmp_path, reg):
    return RuntimeSupervisor(
        registry=reg,
        lease=None,
        state_store=RuntimeStateStore(tmp_path / "state.json"),
        workers=FakeSystemd(),
        clock=FakeClock(),
    )


def test_supervisor_ensure_via_alias_starts_canonical_and_syncs_controller(tmp_path):
    reg = _registry_with_pair()
    reg.register_alias("qwen4-lite", "qwen4")
    sup = _supervisor(tmp_path, reg)
    assert sup.ensure_model("qwen4-lite") == "qwen4"
    status = sup.status()
    assert status["resident_model"] == "qwen4"
    assert status["phase"] == LifecycleState.READY.value
    # request-path controller is now fail-closed on the alias identity
    fp = reg.get("qwen4").effective_fingerprint()
    assert sup.controller.verify_alias("qwen4-lite", fp) is True
    assert sup.controller.verify_alias("qwen4-lite", "f" * 64) is False


def test_controller_alias_without_fingerprint_still_rejected():
    """The pre-existing controller fail-closed rule is untouched: an alias
    whose canonical has no verified fingerprint is rejected."""
    from optimizer_platform.modules.operations.model_residency import (
        ResidencyController,
    )

    controller = ResidencyController(budget_mib=16384, ttl_seconds=60.0, queue_maxsize=8)
    with pytest.raises(AliasMismatch):
        controller.register_alias("qwen4-lite", "qwen4")