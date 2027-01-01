"""Slice 8 (RED first): consumer-state and provider-resolution findings.

Covers the exact failure class of the 2026-12 incident: persisted selections
(desktop composer pick, session model_config, config default, profile agent
default) that reference providers or models the current registry cannot
resolve, plus dead provider endpoints and invalid top-level context settings.
"""
from __future__ import annotations

from optimizer_platform.integrations.model_gateway.sources import (
    AppSnapshot,
    DesktopSelection,
    SessionModelRef,
)
from optimizer_platform.modules.model_gateway.analysis import (
    CONTEXT_SETTING_MISMATCH,
    DEAD_PROVIDER,
    DEFAULT_MODEL_UNREGISTERED,
    DEFAULT_PROVIDER_UNKNOWN,
    DESKTOP_STALE_PICK,
    UNRESOLVABLE_SESSION,
    analyze,
)
from optimizer_platform.modules.model_gateway.domain import ModelEntry, SourceKind

GATEWAY = "http://127.0.0.1:19091/v1"
DEAD = "http://127.0.0.1:17200/v1"


def _entry(provider_id: str, model_id: str, base_url: str = GATEWAY,
           context_length: int | None = None) -> ModelEntry:
    return ModelEntry(
        provider_id=provider_id, model_id=model_id, display_name=model_id,
        base_url=base_url, api_protocol="openai-completions",
        context_length=context_length, max_output_tokens=None,
        modalities=("text",), tool_call_support=None, reasoning_support=False,
        reasoning_effort_options=(), quantization=None, runtime=None,
        adapter_id=None, adapter_applied=None, authentication_reference=None,
        availability="registered", verification_status="UNVERIFIED",
        source=SourceKind.HERMES,
    )


def _hermes_snap(entries=(), *, provider_ids=("local-128k",), default=None,
                 top_context=None, top_base=None, name="hermes") -> AppSnapshot:
    return AppSnapshot(
        app=SourceKind.HERMES, path=f"~/.hermes/{name}/config.yaml",
        source_sha256="0" * 64, entries=tuple(entries), default_model=default,
        provider_ids=tuple(provider_ids), top_level_context=top_context,
        top_level_base_url=top_base,
    )


def _kinds(findings) -> list[str]:
    return [f.kind for f in findings]


def test_default_provider_unknown_flagged() -> None:
    snap = _hermes_snap([_entry("local-128k", "muse-x-128k")],
                        default=("ghost-provider", "muse-x-128k"))
    findings = analyze({"hermes": snap})
    assert DEFAULT_PROVIDER_UNKNOWN in _kinds(findings)
    hit = next(f for f in findings if f.kind == DEFAULT_PROVIDER_UNKNOWN)
    assert hit.app == "hermes"
    assert "ghost-provider" in hit.detail


def test_bare_custom_default_not_flagged_as_unknown_provider() -> None:
    # Hermes resolves a bare "custom" provider through the model section;
    # it is not a config.yaml provider key and must not be reported as gone.
    snap = _hermes_snap([_entry("local-128k", "muse-x-128k")],
                        default=("custom", "muse-x-128k"))
    assert DEFAULT_PROVIDER_UNKNOWN not in _kinds(analyze({"hermes": snap}))


def test_default_model_unregistered_flagged_even_without_router() -> None:
    # The llm-orchestrator case: provider key exists, model id is registered
    # nowhere — the pick can never resolve, with no router snapshot at all.
    snap = _hermes_snap([_entry("custom", "ornith35b_mtp", base_url=DEAD)],
                        provider_ids=("custom",), default=("custom", "ornith35b_apex_64k_s1"))
    findings = analyze({"hermes": snap})
    assert DEFAULT_MODEL_UNREGISTERED in _kinds(findings)
    hit = next(f for f in findings if f.kind == DEFAULT_MODEL_UNREGISTERED)
    assert "ornith35b_apex_64k_s1" in hit.detail


def test_desktop_stale_pick_flagged_against_hermes_registry() -> None:
    snap = _hermes_snap([_entry("local-128k", "muse-selected-hermes-128k",
                                context_length=131072)])
    desktop = DesktopSelection(provider="ornith15-agent64k", model="ornith15-agent64k",
                                source="manual", source_sha256="1" * 64)
    findings = analyze({"hermes": snap}, desktop=desktop)
    assert DESKTOP_STALE_PICK in _kinds(findings)
    hit = next(f for f in findings if f.kind == DESKTOP_STALE_PICK)
    assert "ornith15-agent64k" in hit.detail


def test_desktop_valid_pick_not_flagged() -> None:
    snap = _hermes_snap([_entry("local-128k", "muse-selected-hermes-128k")])
    desktop = DesktopSelection(provider="local-128k", model="muse-selected-hermes-128k",
                                source="manual", source_sha256="1" * 64)
    assert DESKTOP_STALE_PICK not in _kinds(analyze({"hermes": snap}, desktop=desktop))


def test_desktop_pick_with_dead_model_flagged() -> None:
    snap = _hermes_snap([_entry("local-128k", "muse-selected-hermes-128k")])
    desktop = DesktopSelection(provider="local-128k", model="ornith15-agent64k",
                                source="manual", source_sha256="1" * 64)
    findings = analyze({"hermes": snap}, desktop=desktop)
    hit = next(f for f in findings if f.kind == DESKTOP_STALE_PICK)
    assert "ornith15-agent64k" in hit.detail


def test_unresolvable_sessions_grouped_by_provider_model() -> None:
    snap = _hermes_snap([_entry("local-128k", "muse-x-128k")], provider_ids=("local-128k",))
    sessions = (
        SessionModelRef("s1", "ornith15-agent64k", "ornith15-agent64k", None, False, ".hermes"),
        SessionModelRef("s2", "ornith15-agent64k", "ornith15-agent64k", None, False, "llm-docs"),
        SessionModelRef("s3", "qwen38_27b", "custom:qwen38-local", None, False, "default"),
        SessionModelRef("s4", "muse-x-128k", "local-128k", None, False, "default"),
        SessionModelRef("s5", "anything", "custom", None, False, "default"),
    )
    findings = analyze({"hermes": snap}, sessions=sessions)
    hits = [f for f in findings if f.kind == UNRESOLVABLE_SESSION]
    # s1+s2 group, s3 groups separately; s4 resolves, s5 is bare custom.
    assert len(hits) == 2
    by_detail = sorted(hits, key=lambda f: f.detail)
    assert "s1" in by_detail[0].detail and "s2" in by_detail[0].detail
    assert "qwen38-local" in by_detail[1].detail


def test_dead_provider_endpoint_flagged_per_app() -> None:
    dsh = AppSnapshot(
        app=SourceKind.DSH, path="~/.dsh/settings.yaml", source_sha256="2" * 64,
        entries=(_entry("custom", "ornith35b_mtp", base_url=DEAD),),
        provider_ids=("custom",),
    )
    hermes = _hermes_snap([_entry("local-128k", "muse-x-128k")], top_base=DEAD,
                          name="llm-orchestrator")
    liveness = {DEAD: False, GATEWAY: True}
    findings = analyze({"dsh": dsh, "hermes:llm-orchestrator": hermes}, liveness=liveness)
    hits = [f for f in findings if f.kind == DEAD_PROVIDER]
    apps = sorted({f.app for f in hits})
    assert apps == ["dsh", "hermes:llm-orchestrator"]
    # hermes top-level base_url (bare-custom endpoint) counts as dead too
    hermes_hit = next(f for f in hits if f.app == "hermes:llm-orchestrator")
    assert DEAD in hermes_hit.model_id


def test_no_dead_provider_without_liveness_map() -> None:
    dsh = AppSnapshot(
        app=SourceKind.DSH, path="~/.dsh/settings.yaml", source_sha256="2" * 64,
        entries=(_entry("custom", "x", base_url=DEAD),), provider_ids=("custom",))
    assert DEAD_PROVIDER not in _kinds(analyze({"dsh": dsh}))


def test_context_setting_mismatch_flagged_for_hermes_only() -> None:
    snap = _hermes_snap([_entry("local-128k", "muse-selected-hermes-128k",
                                 context_length=131072)],
                        default=("local-128k", "muse-selected-hermes-128k"),
                        top_context=196608)
    findings = analyze({"hermes": snap})
    hit = next(f for f in findings if f.kind == CONTEXT_SETTING_MISMATCH)
    assert hit.model_id == "muse-selected-hermes-128k"
    assert "196608" in hit.detail and "131072" in hit.detail


def test_context_setting_match_not_flagged() -> None:
    snap = _hermes_snap([_entry("local-128k", "m", context_length=131072)],
                        default=("local-128k", "m"), top_context=131072)
    assert CONTEXT_SETTING_MISMATCH not in _kinds(analyze({"hermes": snap}))


def test_profile_snapshots_are_analyzed_like_main() -> None:
    # Agent profiles keep their own config.yaml; a legacy profile snapshot
    # (app name "hermes:llm-orchestrator") must get the same selection checks
    # as the main config — the apex_64k_s1 default is registered nowhere.
    profile = _hermes_snap(
        [_entry("custom", "ornith35b_mtp", base_url=DEAD)],
        provider_ids=("custom",), default=("custom", "ornith35b_apex_64k_s1"),
        name="llm-orchestrator")
    findings = analyze({"hermes:llm-orchestrator": profile})
    hit = next(f for f in findings if f.kind == DEFAULT_MODEL_UNREGISTERED)
    assert hit.app == "hermes:llm-orchestrator"
    assert "ornith35b_apex_64k_s1" in hit.detail


def test_default_unregistered_when_provider_declares_zero_models() -> None:
    # The video/render profile case: provider key exists but ships no models,
    # so the persisted default can never resolve — flag it, empty pool or not.
    snap = _hermes_snap([], provider_ids=("custom",),
                        default=("custom", "thinkingcap-qwen3.6-27b-mtp@q3_k_m"))
    findings = analyze({"hermes": snap})
    hit = next(f for f in findings if f.kind == DEFAULT_MODEL_UNREGISTERED)
    assert "thinkingcap-qwen3.6-27b-mtp@q3_k_m" in hit.detail
