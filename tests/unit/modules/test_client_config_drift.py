"""TDD tests for Phase 9 — Client Configuration Drift Remediation (D1-D14).

Design sources: audit phase9/OPENCODE_CONFIG_AUDIT.md, HERMES_CONFIG_AUDIT.md,
SESSION_MODEL_DRIFT.csv; phase7/SESSION_POLICY_V2.md (pin-on-admission, P2/P6).

CPU test matrix coverage (user Phase 9 §6):
D1 default model resolution / D2 build+plan resolution / D3 session pinning /
D4 session restoration / D5 agent inheritance / D6 subagent inheritance /
D7 thinking client routing (stale guard) / D8 alias consistency /
D9 adapter identity / D10 context length compatibility / D11 fallback /
D12 retry / D13 unknown model rejection / D14 configuration rollback.

Invariants: never silently change a pinned session's model; never guess
unknown compatibility (escalate); fallback/retry never mutate the model;
rollback discards candidates only (production untouched).
Pure domain logic: no SDK/DB/GPU/network. RED-first via in-test imports.
"""
import pytest

# --- fixtures: real audit shapes (opencode.json / resident / drift rows) ---

_OCCONFIG = {
    "model": "local-512k/swift-selected-harness-512k",
    "agent": {
        "build": {"model": "local-512k/swift-selected-harness-512k#low"},
        "plan": {"model": "local-512k/swift-selected-harness-512k#low"},
        "loto-forecast": {},
    },
}
_RESIDENT = ("local-192k", "swift-qwen4-35b-a3b-nvfp4-basalt-192k", None)  # plain 192K
_ROUTABLE = {"swift-selected-harness-512k", "muse-glimmer-192k", "swift-qwen4-35b-a3b-nvfp4-basalt-192k",
             "swift-basalt-v012-plain"}
_ALIASES = {"swift-opencode-atomic": "swift-basalt-v012-plain",
            "swift-qwen4-35b-a3b-lora-opt-20261230194527-3039644-512k": "swift-selected-harness-512k"}


def _mod():
    from optimizer_platform.modules.client_config_drift import drift
    return drift


# D1 default model resolution
def test_d1_default_model_resolution():
    d = _mod()
    ref = d.resolve_default(_OCCONFIG)
    assert ref == d.ModelRef("local-512k", "swift-selected-harness-512k", None)


# D2 build/plan model resolution
def test_d2_build_plan_resolution_distinct_from_default_variant():
    d = _mod()
    build = d.resolve_agent_model(_OCCONFIG, "build")
    plan = d.resolve_agent_model(_OCCONFIG, "plan")
    assert build.model_id == plan.model_id == "swift-selected-harness-512k"
    assert build.variant == "low"  # explicit #low variant parsed
    assert d.resolve_effective(_OCCONFIG, "build") == build  # agent wins over default


# D3 session model pinning (pin at admission; no implicit change)
def test_d3_session_pinning_rejects_implicit_change():
    d = _mod()
    pol = d.SessionPolicy()
    first = d.ModelRef("local-192k", "swift-qwen4-35b-a3b-nvfp4-basalt-192k", "medium")
    pol.pin("ses_a", first)
    assert pol.resolve("ses_a") == first
    other = d.ModelRef("local-512k", "swift-selected-harness-512k", "low")
    with pytest.raises(d.PinViolation):
        pol.pin("ses_a", other)  # pinned session never switches implicitly
    assert pol.resolve("ses_a") == first  # pin unchanged after violation


# D4 session restoration (restore uses stored ref; no re-resolution)
def test_d4_session_restoration_uses_stored_ref():
    d = _mod()
    pol = d.SessionPolicy()
    stored = d.ModelRef("local-512k", "swift-qwen4-35b-a3b-nvfp4-basalt-512k", "low")
    pol.restore("ses_r", stored)
    assert pol.resolve("ses_r") == stored
    # restoration does not fall back to config default when stored differs
    assert pol.resolve("ses_r") != d.resolve_default(_OCCONFIG)


# D5 agent model inheritance (agent without model inherits default, recorded)
def test_d5_agent_inheritance_from_default():
    d = _mod()
    ref = d.resolve_effective(_OCCONFIG, "loto-forecast")
    assert ref == d.resolve_default(_OCCONFIG)
    assert d.resolve_agent_model(_OCCONFIG, "loto-forecast") is None  # no explicit model


# D6 subagent model inheritance (subagent inherits agent ref; no own config)
def test_d6_subagent_inherits_agent_ref():
    d = _mod()
    agent_ref = d.resolve_effective(_OCCONFIG, "build")
    sub = d.subagent_model(agent_ref)
    assert sub == agent_ref


# D7 thinking client request routing (stale guard: skip when pin/resident differs)
def test_d7_thinking_routing_stale_guard_skips_on_mismatch():
    d = _mod()
    req512 = d.ModelRef("local-512k", "swift-qwen4-35b-a3b-nvfp4-basalt-512k", None)
    assert d.thinking_route(req512, _RESIDENT, stale_guard=True).action == "SKIP"
    assert d.thinking_route(req512, _RESIDENT, stale_guard=False).action == "ROUTE"
    # matching request always routes even with guard on
    assert d.thinking_route(_RESIDENT, _RESIDENT, stale_guard=True).action == "ROUTE"


# D8 alias consistency (router aliases resolve; primary ids pass through)
def test_d8_alias_consistency():
    d = _mod()
    assert d.alias_consistency("swift-opencode-atomic", _ROUTABLE, _ALIASES) == "ALIAS"
    assert d.alias_consistency(_ALIASES["swift-opencode-atomic"], _ROUTABLE, _ALIASES) == "ROUTABLE"
    assert d.alias_consistency("swift-eval", _ROUTABLE, _ALIASES) == "BROKEN"


# D9 adapter identity (adapter set difference changes logical identity)
def test_d9_adapter_identity_difference_is_distinct():
    d = _mod()
    harness = ("dymoo--Qwen4-35B-A3B-Pi-Hermes-Concise-LoRA@0.6",)
    plain = ()
    assert d.adapter_identity_equal(harness, harness)
    assert not d.adapter_identity_equal(harness, plain)  # tier-2 differs -> no adoption


# D10 context length compatibility (resident ctx must cover requested)
def test_d10_context_length_compatibility():
    d = _mod()
    assert d.ctx_compatible(requested=196608, resident=196608)
    assert d.ctx_compatible(requested=131072, resident=196608)
    assert not d.ctx_compatible(requested=524288, resident=196608)  # 512K > 192K resident


# D11 fallback behavior (only on explicit failure event; never implicit)
def test_d11_fallback_requires_explicit_event():
    d = _mod()
    fb = d.FallbackPolicy(fallback=("local-192k/nemo-192k",))
    assert fb.on_failure(explicit_event=True).triggered
    assert not fb.on_failure(explicit_event=False).triggered  # no implicit fallback
    # fallback never mutates a pinned session
    pol = d.SessionPolicy()
    pol.pin("s", _RESIDENT[:2] + (None,))
    fb.on_failure(explicit_event=True)
    assert pol.resolve("s") == _RESIDENT[:2] + (None,)


# D12 retry behavior (bounded retries; model unchanged across retries)
def test_d12_retry_bounded_and_model_stable():
    d = _mod()
    ref = d.ModelRef("local-192k", "swift-qwen4-35b-a3b-nvfp4-basalt-192k", "medium")
    r = d.RetryPolicy(api_max_retries=1, model_ref=ref)
    assert r.max_attempts == 2  # 1 + retries
    assert all(r.ref_for_attempt(i) == ref for i in range(r.max_attempts))  # model stable across retries


# D13 unknown model rejection (never guess; escalate)
def test_d13_unknown_model_rejection():
    d = _mod()
    with pytest.raises(d.UnknownModelError):
        d.reject_unknown("definitely-not-a-model", _ROUTABLE, _ALIASES)
    # known/alias ids pass
    d.reject_unknown("muse-glimmer-192k", _ROUTABLE, _ALIASES)
    d.reject_unknown("swift-opencode-atomic", _ROUTABLE, _ALIASES)


# D14 configuration rollback (discard candidates; verify original sha; production untouched)
def test_d14_configuration_rollback_discards_candidates_only():
    d = _mod()
    plan = d.RollbackPlan(
        candidates=["phase9/CONFIG_CANDIDATES/opencode.candidate.json",
                    "phase9/CONFIG_CANDIDATES/opencode.diff"],
        originals={"~/.config/opencode/opencode.json": "f896dccbe9dd3df7a5df67b7025f8a426bcf922abe1a8165537376c4463bf381"},
    )
    result = plan.discard()
    assert set(result.discarded) == set(plan.candidates)
    assert result.production_untouched  # no original file was modified
    assert plan.verify_original_sha("f896dccbe9dd3df7a5df67b7025f8a426bcf922abe1a8165537376c4463bf381")
    assert not plan.verify_original_sha("0" * 64)