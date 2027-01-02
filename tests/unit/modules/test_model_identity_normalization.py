"""TDD tests for Phase 8 Step A — Model Identity Normalization (N1-N14).

Design source: audit phase7/MODEL_IDENTITY_THREE_LAYER.md (3 tiers, R-1..R-6),
phase7/STEP_AB_DESIGN.md. Scope (user Phase 8 instruction): Physical/Weight
Identity, Logical Model Identity, Runtime Configuration Identity, Alias
Mapping, Compatibility Validation.

Invariants under test:
- different weights are NEVER merged (cross-tier1 alias rejected)
- unknown compatibility is NEVER guessed (escalate, not adopt)
- existing aliases are never deleted/overwritten
- in-use model ids are never mutated (registry adds mappings only)

No SDK/DB/GPU/network. RED-first: modules imported inside tests until implemented.
"""
import pytest

# --- shared fixtures (pure data; 32/3/4 weights split from Phase 1 stat) ---

_SWIFT = {"weights_path": "/mnt/e/env/models/Swift-Qwen4-35B-A3B-Basalt/Swift-Qwen4-35B-A3B-NVFP4.basalt", "weights_size": 34384266875, "weights_inode": "45916151", "quantization": "nvfp4"}
_SRCDEV = {"weights_path": "/mnt/e/env/models/basalt/Qwen4-35B-A3B-NVFP4.basalt", "weights_size": 34384266513, "weights_inode": "56248936", "quantization": "nvfp4"}
_THINKCAP = {"weights_path": "/mnt/e/env/models/ThinkingCap-Qwen4-35B-A3B-Basalt/ThinkingCap-Qwen4-35B-A3B-NVFP4.basalt", "weights_size": 34384266247, "weights_inode": "45263947", "quantization": "nvfp4"}
_HARNESS = (("dymoo--Qwen4-35B-A3B-Pi-Hermes-Concise-LoRA", 0.6),)


def _weight(**kw):
    from optimizer_platform.modules.model_identity_normalization.identities import (
        WeightIdentity,
    )
    return WeightIdentity(**{**_SWIFT, **kw})


def _logical(weight=None, adapters=()):
    from optimizer_platform.modules.model_identity_normalization.identities import (
        LogicalModelIdentity,
    )
    return LogicalModelIdentity(weight=weight or _weight(), adapters=adapters)


def _runtime(logical=None, max_context=196608, kv_format="int8", engine_release="v0.12.0", launch_params=()):
    from optimizer_platform.modules.model_identity_normalization.identities import (
        RuntimeConfigIdentity,
    )
    return RuntimeConfigIdentity(logical=logical or _logical(), max_context=max_context, kv_format=kv_format, engine_release=engine_release, launch_params=launch_params)


# --- Tier 1: Physical / Weight Identity ---


def test_n1_distinct_weights_produce_distinct_tier1_identities():
    keys = {
        _weight(**w).identity_key()
        for w in (_SWIFT, _SRCDEV, _THINKCAP)
    }
    assert len(keys) == 3  # 32/3/4 split: three distinct physical weights -> three identities


def test_n2_identical_weight_artifact_produces_identical_tier1_identity():
    assert _weight().identity_key() == _weight().identity_key()
    assert _weight().identity_key() != _weight(weights_size=34384266874).identity_key()


# --- Tier 2: Logical Model Identity ---


def test_n3_logical_identity_tracks_adapter_set_order_independent():
    plain = _logical()
    harness = _logical(adapters=_HARNESS)
    assert plain.identity_key() != harness.identity_key()  # adapter changes weight composition
    a = _logical(adapters=(("a.gguf", 0.5), ("b.gguf", 0.6)))
    b = _logical(adapters=(("b.gguf", 0.6), ("a.gguf", 0.5)))
    assert a.identity_key() == b.identity_key()  # same set, different order -> identical
    c = _logical(adapters=(("a.gguf", 0.5),))
    assert c.identity_key() != a.identity_key()  # different set -> different identity


# --- Tier 3: Runtime Configuration Identity ---


def test_n4_runtime_identity_tracks_ctx_kv_engine_params():
    base = _runtime()
    assert base.identity_key() != _runtime(max_context=524288).identity_key()
    assert base.identity_key() != _runtime(kv_format="bf16").identity_key()
    assert base.identity_key() != _runtime(engine_release="src-dev").identity_key()
    assert base.identity_key() != _runtime(launch_params=(("pool-workers", "4"),)).identity_key()


def test_n5_identity_keys_are_deterministic_canonical_sha256():
    r1 = _runtime()
    r2 = _runtime(launch_params=(("pool-workers", "4"), ("expert-cache", "on")))
    r3 = _runtime(launch_params=(("expert-cache", "on"), ("pool-workers", "4")))
    assert r1.identity_key() == _runtime().identity_key()
    assert r2.identity_key() == r3.identity_key()  # param order canonicalized
    assert len(r1.identity_key()) == 64
    int(r1.identity_key(), 16)  # hex


# --- Alias Mapping (registry) ---


def test_n6_registry_register_and_resolve_roundtrip():
    from optimizer_platform.modules.model_identity_normalization.registry import (
        ModelIdentityRegistry,
        UnknownModelIdError,
    )
    reg = ModelIdentityRegistry()
    rt = _runtime()
    reg.register_model("swift-qwen4-35b-a3b-nvfp4-basalt-192k", rt)
    assert reg.resolve("swift-qwen4-35b-a3b-nvfp4-basalt-192k") is rt
    with pytest.raises(UnknownModelIdError):
        reg.resolve("not-registered")


def test_n7_alias_within_same_tier1_resolves_to_target():
    from optimizer_platform.modules.model_identity_normalization.registry import (
        ModelIdentityRegistry,
    )
    reg = ModelIdentityRegistry()
    rt = _runtime()
    reg.register_model("canonical-192k", rt)
    reg.register_alias("legacy-plain-192k", "canonical-192k", alias_weight=_weight())
    assert reg.resolve("legacy-plain-192k") is rt
    assert "legacy-plain-192k" in reg.aliases_of("canonical-192k")


def test_n8_cross_tier1_alias_is_rejected():
    from optimizer_platform.modules.model_identity_normalization.registry import (
        CrossTier1AliasError,
        ModelIdentityRegistry,
    )
    reg = ModelIdentityRegistry()
    reg.register_model("swift-canonical", _runtime())
    with pytest.raises(CrossTier1AliasError):
        reg.register_alias("srcdev-alias", "swift-canonical", alias_weight=_weight(**_SRCDEV))


def test_n9_existing_alias_is_never_deleted_or_overwritten():
    from optimizer_platform.modules.model_identity_normalization.registry import (
        AliasCollisionError,
        ModelIdentityRegistry,
    )
    reg = ModelIdentityRegistry()
    reg.register_model("canonical-192k", _runtime())
    reg.register_alias("legacy-192k", "canonical-192k", alias_weight=_weight())
    with pytest.raises(AliasCollisionError):
        reg.register_alias("legacy-192k", "canonical-192k", alias_weight=_weight())
    # existing alias still resolves (not deleted)
    assert "legacy-192k" in reg.aliases_of("canonical-192k")
    # alias name colliding with an existing model id is also rejected
    with pytest.raises(AliasCollisionError):
        reg.register_alias("canonical-192k", "canonical-192k", alias_weight=_weight())


def test_n10_alias_to_unregistered_target_is_rejected():
    from optimizer_platform.modules.model_identity_normalization.registry import (
        ModelIdentityRegistry,
        UnknownModelIdError,
    )
    reg = ModelIdentityRegistry()
    with pytest.raises(UnknownModelIdError):
        reg.register_alias("x-alias", "missing-target", alias_weight=_weight())


# --- Compatibility Validation ---


def test_n11_ctx_sufficiency_adopts_resident_otherwise_escalates():
    from optimizer_platform.modules.model_identity_normalization.compatibility import (
        validate_compatibility,
    )
    resident_512 = _runtime(max_context=524288)
    req_192 = _runtime(max_context=196608)
    req_512 = _runtime(max_context=524288)
    assert validate_compatibility(req_192, resident_512).action == "ADOPT_RESIDENT"
    esc = validate_compatibility(req_512, _runtime(max_context=196608))
    assert esc.action == "ESCALATE"
    assert "CONTEXT" in esc.reason


def test_n12_weights_and_adapter_differences_reject():
    from optimizer_platform.modules.model_identity_normalization.compatibility import (
        validate_compatibility,
    )
    resident = _runtime()
    # different weights (32/3/4 split) -> never merge
    reject_w = validate_compatibility(_runtime(logical=_logical(weight=_weight(**_SRCDEV))), resident)
    assert reject_w.action == "REJECT"
    assert "WEIGHTS" in reject_w.reason
    # same weights, different adapter set -> different logical model -> reject
    reject_a = validate_compatibility(_runtime(logical=_logical(adapters=_HARNESS)), resident)
    assert reject_a.action == "REJECT"
    assert "ADAPTER" in reject_a.reason


def test_n13_unknown_runtime_differences_escalate_never_guess():
    from optimizer_platform.modules.model_identity_normalization.compatibility import (
        validate_compatibility,
    )
    resident = _runtime(kv_format="int8")
    dec = validate_compatibility(_runtime(kv_format="bf16"), resident)
    assert dec.action == "ESCALATE"  # unknown compatibility is not guessed as compatible
    assert "RUNTIME" in dec.reason


# --- 32/3/4 registry sample: no cross-weights merge, ids preserved ---


def test_n14_registry_partitions_32_3_4_without_cross_weights_merge():
    from optimizer_platform.modules.model_identity_normalization.registry import (
        ModelIdentityRegistry,
    )
    reg = ModelIdentityRegistry()
    ids = []
    for i in range(32):
        mid = f"swift-selected-fam{i}-192k"
        reg.register_model(mid, _runtime())
        ids.append(mid)
    for i in range(3):
        mid = f"srcdev-qwen4-{(192, 256, 512)[i]}k"
        reg.register_model(mid, _runtime(logical=_logical(weight=_weight(**_SRCDEV)), engine_release="src-dev"))
        ids.append(mid)
    for i in range(4):
        mid = f"thinkingcap-optimized-{(128, 192, 256, 512)[i]}k"
        reg.register_model(mid, _runtime(logical=_logical(weight=_weight(**_THINKCAP))))
        ids.append(mid)
    partition = reg.tier1_partition()
    assert len(partition) == 3  # three physical weights -> three partitions
    sizes = sorted(len(v) for v in partition.values())
    assert sizes == [3, 4, 32]
    # in-use ids are preserved as registered (registry never mutates them)
    assert set(ids) <= set(reg.registered_ids())