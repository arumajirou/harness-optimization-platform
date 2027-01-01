"""Cross-application gap analysis for the unified local model gateway.

Compares every application snapshot (opencode / dsh / hermes, including the
per-profile Hermes agent configs) against the gateway catalog (router
``/v1/models`` when available, otherwise the canonical opencode config) and
reports actionable findings.  Also cross-checks the *persisted consumer
state* that lives outside those files — the Hermes Desktop composer pick and
the ``state.db`` session model bindings — because that is where a stale
provider selection survives a config rewrite and surfaces as
``agent init failed: Unknown provider ...``.  Pure logic; deterministic
output order; endpoint liveness is injected, never probed here.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from optimizer_platform.integrations.model_gateway.sources import (
    AppSnapshot,
    DesktopSelection,
    SessionModelRef,
)
from optimizer_platform.modules.model_gateway.domain import SourceKind

STALE = "STALE"
STALE_DEFAULT = "STALE_DEFAULT"
MISSING_FROM_APP = "MISSING_FROM_APP"
DUPLICATE_ALIAS = "DUPLICATE_ALIAS"
CONTEXT_MISMATCH = "CONTEXT_MISMATCH"
CAPABILITY_MISMATCH = "CAPABILITY_MISMATCH"
DEFAULT_PROVIDER_UNKNOWN = "DEFAULT_PROVIDER_UNKNOWN"
DEFAULT_MODEL_UNREGISTERED = "DEFAULT_MODEL_UNREGISTERED"
CONTEXT_SETTING_MISMATCH = "CONTEXT_SETTING_MISMATCH"
DESKTOP_STALE_PICK = "DESKTOP_STALE_PICK"
UNRESOLVABLE_SESSION = "UNRESOLVABLE_SESSION"
DEAD_PROVIDER = "DEAD_PROVIDER"


@dataclass(frozen=True)
class Finding:
    kind: str
    model_id: str
    app: str | None
    detail: str


def _normalize_provider(ref: str) -> str:
    """Hermes session/default provider refs may carry the ``custom:`` prefix."""
    return ref.removeprefix("custom:")


def _provider_ids(snap: AppSnapshot) -> set[str]:
    if snap.provider_ids:
        return set(snap.provider_ids)
    # Snapshots built without the field (older callers/tests): fall back to
    # the providers that actually contributed entries.
    return {e.provider_id for e in snap.entries}


def _default_and_context_findings(app_name: str, snap: AppSnapshot) -> list[Finding]:
    """Selection-health checks that need no catalog: the app's own default."""
    out: list[Finding] = []
    if snap.default_model is None:
        return out
    provider, model = snap.default_model
    normalized = _normalize_provider(provider)
    declared = _provider_ids(snap)
    if declared and normalized != "custom" and normalized not in declared:
        out.append(Finding(
            DEFAULT_PROVIDER_UNKNOWN, model, app_name,
            f"{app_name} default provider {provider!r} is not a declared provider"))
        return out
    if normalized == "custom":
        # A bare ``custom`` selection resolves through the model section;
        # any registered model id is a plausible target there.
        known = {e.model_id for e in snap.entries}
    else:
        known = {e.model_id for e in snap.entries if e.provider_id == normalized}
    if model not in known:
        out.append(Finding(
            DEFAULT_MODEL_UNREGISTERED, model, app_name,
            f"{app_name} default model {model!r} is not registered under "
            f"provider {provider!r}"))
    if snap.app is SourceKind.HERMES and snap.top_level_context is not None:
        match = [e for e in snap.entries
                 if _normalize_provider(e.provider_id) == normalized and e.model_id == model]
        if len(match) == 1 and match[0].context_length is not None \
                and match[0].context_length != snap.top_level_context:
            out.append(Finding(
                CONTEXT_SETTING_MISMATCH, model, app_name,
                f"model.context_length {snap.top_level_context} != default model "
                f"context {match[0].context_length}"))
    return out


def _dead_provider_findings(app_name: str, snap: AppSnapshot,
                            liveness: Mapping[str, bool] | None) -> list[Finding]:
    """Report (never remove) providers whose endpoint does not answer."""
    if liveness is None:
        return []
    out: list[Finding] = []
    by_url: dict[str, list] = {}
    for entry in snap.entries:
        by_url.setdefault(entry.base_url, []).append(entry)
    dead = sorted(url for url in by_url if liveness.get(url) is False)
    if snap.top_level_base_url and liveness.get(snap.top_level_base_url) is False:
        dead.append(snap.top_level_base_url)
        dead.sort()
    for url in dead:
        entries = by_url.get(url, [])
        providers = sorted({e.provider_id for e in entries})
        detail = (f"{len(entries)} model(s) on unresponsive endpoint "
                  f"{url!r}")
        if providers:
            detail += f" (providers: {', '.join(providers)})"
        out.append(Finding(DEAD_PROVIDER, url, app_name, detail))
    return out


def _desktop_pick_findings(hermes: AppSnapshot | None,
                           desktop: DesktopSelection | None) -> list[Finding]:
    """The Desktop composer pick persists outside config.yaml; check it too."""
    if desktop is None or hermes is None:
        return []
    if not desktop.provider and not desktop.model:
        return []
    out: list[Finding] = []
    declared = _provider_ids(hermes)
    all_models = {e.model_id for e in hermes.entries}
    origin = f"source={desktop.source!r}"
    if desktop.provider is None:
        if desktop.model not in all_models:
            out.append(Finding(
                DESKTOP_STALE_PICK, desktop.model or "", "hermes",
                f"persisted pick model {desktop.model!r} ({origin}) is not "
                "registered in any hermes provider"))
        return out
    normalized = _normalize_provider(desktop.provider)
    if normalized == "custom":
        if desktop.model not in all_models:
            out.append(Finding(
                DESKTOP_STALE_PICK, desktop.model or "", "hermes",
                f"persisted pick {desktop.provider!r}/{desktop.model!r} ({origin}) "
                "is not registered in any hermes provider"))
    elif normalized in declared:
        scoped = {e.model_id for e in hermes.entries if e.provider_id == normalized}
        if desktop.model is None or desktop.model not in scoped:
            out.append(Finding(
                DESKTOP_STALE_PICK, desktop.model or "", "hermes",
                f"persisted pick {desktop.provider!r}/{desktop.model!r} ({origin}) "
                f"is not registered under provider {desktop.provider!r}"))
    else:
        out.append(Finding(
            DESKTOP_STALE_PICK, desktop.model or "", "hermes",
            f"persisted pick provider {desktop.provider!r} ({origin}) is not "
            "a declared hermes provider"))
    return out


def unresolvable_session_refs(hermes: AppSnapshot | None,
                              sessions: Sequence[SessionModelRef]) -> list[SessionModelRef]:
    """Persisted session bindings the current Hermes registry cannot resolve."""
    if not sessions or hermes is None:
        return []
    declared = _provider_ids(hermes)
    all_models = {e.model_id for e in hermes.entries}
    out: list[SessionModelRef] = []
    for ref in sessions:
        if ref.provider is None:
            continue
        normalized = _normalize_provider(ref.provider)
        if normalized == "custom" or normalized in declared:
            continue
        if ref.model in all_models:
            continue
        out.append(ref)
    return out


def _session_findings(hermes: AppSnapshot | None,
                      sessions: Sequence[SessionModelRef]) -> list[Finding]:
    """Group persisted session bindings that the current registry cannot resolve."""
    groups: dict[tuple[str, str | None], list[SessionModelRef]] = {}
    for ref in unresolvable_session_refs(hermes, sessions):
        normalized = _normalize_provider(ref.provider or "")
        groups.setdefault((normalized, ref.model), []).append(ref)
    out: list[Finding] = []
    for (provider, model), refs in sorted(
            groups.items(), key=lambda item: (item[0][0], item[0][1] or "")):
        ids = sorted(ref.session_id for ref in refs)
        shown = ", ".join(ids[:5]) + (f" (+{len(ids) - 5} more)" if len(ids) > 5 else "")
        detail = f"provider {provider!r} model {model!r}: {len(ids)} session(s): {shown}"
        profiles = sorted({ref.profile_name for ref in refs if ref.profile_name})
        if profiles:
            detail += f" (profiles: {', '.join(profiles)})"
        out.append(Finding(UNRESOLVABLE_SESSION, model or "", "hermes", detail))
    return out


def analyze(
    snapshots: Mapping[str, AppSnapshot],
    *,
    desktop: DesktopSelection | None = None,
    sessions: Sequence[SessionModelRef] = (),
    liveness: Mapping[str, bool] | None = None,
) -> list[Finding]:
    """Return every gap between apps and the catalog, deterministically sorted."""
    findings: list[Finding] = []
    router = snapshots.get("router")
    opencode = snapshots.get("opencode")
    if router is not None:
        reference = {e.model_id for e in router.entries}
        gateway_url = router.entries[0].base_url if router.entries else None
    elif opencode is not None:
        reference = {e.model_id for e in opencode.entries}
        gateway_url = None
    else:
        reference = None
        gateway_url = None
    canonical = {e.model_id: e for e in opencode.entries} if opencode is not None else {}

    app_names = sorted(name for name, snap in snapshots.items()
                        if snap.app is not SourceKind.ROUTER)
    for app_name in app_names:
        snap = snapshots[app_name]
        ids = [e.model_id for e in snap.entries]
        by_id: dict[str, list] = {}
        for entry in snap.entries:
            by_id.setdefault(entry.model_id, []).append(entry)
        findings.extend(_default_and_context_findings(app_name, snap))
        findings.extend(_dead_provider_findings(app_name, snap, liveness))

        if reference is not None:
            for entry in snap.entries:
                # only same-endpoint registrations can go stale; models on
                # other endpoints (ollama, beellama, dead routers) are out of scope
                if gateway_url is not None and entry.base_url != gateway_url:
                    continue
                if entry.model_id not in reference:
                    findings.append(Finding(
                        STALE, entry.model_id, app_name,
                        f"registered in {app_name} at the gateway endpoint but absent from the catalog"))
            for model_id in sorted(reference - set(ids)):
                findings.append(Finding(
                    MISSING_FROM_APP, model_id, app_name,
                    f"gateway catalog model not exposed by {app_name}"))

        if snap.default_model is not None and reference is not None:
            default_id = snap.default_model[1]
            if default_id not in reference:
                findings.append(Finding(
                    STALE_DEFAULT, default_id, app_name,
                    f"{app_name} default model is not in the gateway catalog"))

        for model_id, count in sorted(Counter(ids).items()):
            if count > 1:
                providers = sorted({e.provider_id for e in by_id[model_id]})
                findings.append(Finding(
                    DUPLICATE_ALIAS, model_id, app_name,
                    f"same model_id declared {count}x in {app_name} (providers: {', '.join(providers)})"))

        names: dict[str, list[str]] = {}
        for entry in snap.entries:
            names.setdefault(entry.display_name, []).append(entry.model_id)
        for name, model_ids in sorted(names.items()):
            if len(set(model_ids)) > 1:
                findings.append(Finding(
                    DUPLICATE_ALIAS, ",".join(sorted(set(model_ids))), app_name,
                    f"display name {name!r} shared by multiple model_ids"))

        if snap.app is SourceKind.OPENCODE:
            continue  # canonical source: no cross-app mismatch against itself
        for model_id in sorted(set(ids) & set(canonical)):
            app_entry = by_id[model_id][0]
            can_entry = canonical[model_id]
            if (app_entry.context_length is not None and can_entry.context_length is not None
                    and app_entry.context_length != can_entry.context_length):
                findings.append(Finding(
                    CONTEXT_MISMATCH, model_id, app_name,
                    f"context_length {app_entry.context_length} != canonical {can_entry.context_length}"))
            if (app_entry.tool_call_support is not None and can_entry.tool_call_support is not None
                    and app_entry.tool_call_support != can_entry.tool_call_support):
                findings.append(Finding(
                    CAPABILITY_MISMATCH, model_id, app_name,
                    f"tool_call_support {app_entry.tool_call_support} != canonical {can_entry.tool_call_support}"))

    findings.extend(_desktop_pick_findings(snapshots.get("hermes"), desktop))
    findings.extend(_session_findings(snapshots.get("hermes"), sessions))
    findings.sort(key=lambda f: (f.kind, f.app or "", f.model_id))
    return findings
