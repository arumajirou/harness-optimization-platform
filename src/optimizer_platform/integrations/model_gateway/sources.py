"""Source readers for the unified local model gateway.

Each reader normalizes one application's real configuration (or the gateway's
runtime metadata, or Hermes Desktop's persisted consumer state) into
:class:`AppSnapshot` / consumer-state records.  Readers are pure: no network
of their own (the router reader takes an injected ``fetch``), no writes, and
they record the SHA-256 of every file they parse.  Values the source does not
report stay ``None``; nothing is invented.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from optimizer_platform.modules.model_gateway.domain import (
    Availability,
    ModelEntry,
    SourceKind,
    VerificationStatus,
)

_FETCH = Callable[[str], str]


@dataclass(frozen=True)
class AppSnapshot:
    """One application's view of the catalog, plus file-level provenance."""

    app: SourceKind
    path: str
    source_sha256: str
    entries: tuple[ModelEntry, ...]
    default_model: tuple[str, str] | None = None
    problems: tuple[str, ...] = ()
    # Every provider key the file declares, including ones whose models were
    # skipped (no base URL).  Needed to tell "provider gone" from "model gone".
    provider_ids: tuple[str, ...] = ()
    # Top-level ``model.context_length`` (Hermes) when the file carries one.
    top_level_context: int | None = None
    # Top-level ``model.base_url`` (Hermes): the endpoint a bare ``custom``
    # selection actually talks to.
    top_level_base_url: str | None = None


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _read_text(path: Path, what: str) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"{what} config not found: {path}")
    return path.read_text(encoding="utf-8")


def _entry(
    *,
    provider_id: str,
    model_id: str,
    base_url: str,
    source: SourceKind,
    display_name: str | None = None,
    api_protocol: str = "openai-completions",
    context_length: int | None = None,
    max_output_tokens: int | None = None,
    tool_call_support: bool | None = None,
    authentication_reference: str | None = None,
    availability: Availability = Availability.REGISTERED,
) -> ModelEntry:
    return ModelEntry(
        provider_id=provider_id,
        model_id=model_id,
        display_name=display_name or model_id,
        base_url=base_url,
        api_protocol=api_protocol,
        context_length=context_length,
        max_output_tokens=max_output_tokens,
        modalities=("text",),
        tool_call_support=tool_call_support,
        reasoning_support=False,
        reasoning_effort_options=(),
        quantization=None,
        runtime=None,
        adapter_id=None,
        adapter_applied=None,
        authentication_reference=authentication_reference,
        availability=availability,
        verification_status=VerificationStatus.UNVERIFIED,
        source=source,
    )


def read_opencode_config(path: Path) -> AppSnapshot:
    """Parse ``~/.config/opencode/opencode.json`` (the canonical catalog)."""
    text = _read_text(path, "opencode")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"opencode config is not valid JSON: {exc}") from exc
    providers = data.get("provider") or data.get("providers") or {}
    problems: list[str] = []
    entries: list[ModelEntry] = []
    for provider_id, provider in sorted(providers.items()):
        options = provider.get("options") or {}
        base_url = options.get("baseURL") or options.get("base_url") or provider.get("baseURL")
        if not base_url:
            problems.append(f"provider {provider_id!r} has no baseURL; skipped")
            continue
        models = provider.get("models") or {}
        for model_id, model in sorted(models.items()):
            limit = model.get("limit") or {}
            if limit.get("context") is None:
                problems.append(f"{provider_id}/{model_id}: no limit.context; kept with None")
            entries.append(_entry(
                provider_id=provider_id,
                model_id=model_id,
                base_url=base_url,
                source=SourceKind.OPENCODE,
                display_name=model.get("name"),
                context_length=limit.get("context"),
                max_output_tokens=limit.get("output"),
                tool_call_support=bool(model.get("tool_call", False)),
            ))
    default_model = _split_model_ref(data.get("model"))
    return AppSnapshot(
        app=SourceKind.OPENCODE,
        path=str(path),
        source_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        entries=tuple(entries),
        default_model=default_model,
        problems=tuple(problems),
        provider_ids=tuple(sorted(providers)),
    )


def _split_model_ref(ref: Any) -> tuple[str, str] | None:
    if not isinstance(ref, str) or "/" not in ref:
        return None
    provider_id, _, model_id = ref.partition("/")
    if not provider_id or not model_id:
        return None
    return provider_id, model_id


def read_dsh_settings(path: Path) -> AppSnapshot:
    """Parse DSH ``settings.yaml`` (``llm-pi-ai.providers`` layer)."""
    text = _read_text(path, "dsh")
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"dsh settings is not valid YAML: {exc}") from exc
    root = (data.get("llm-pi-ai") or {}).get("providers") or {}
    problems: list[str] = []
    entries: list[ModelEntry] = []
    for provider_id, provider in sorted(root.items()):
        if not isinstance(provider, dict):
            problems.append(f"provider {provider_id!r} is not a mapping; skipped")
            continue
        base_url = provider.get("baseURL")
        if not base_url:
            problems.append(f"provider {provider_id!r} has no baseURL; skipped")
            continue
        api = provider.get("api", "openai-completions")
        default_ctx = provider.get("defaultContextWindow")
        default_max = provider.get("defaultMaxTokens")
        for model in provider.get("models") or []:
            model_id = model.get("id")
            if not model_id:
                problems.append(f"provider {provider_id!r}: model without id; skipped")
                continue
            entries.append(_entry(
                provider_id=provider_id,
                model_id=model_id,
                base_url=base_url,
                source=SourceKind.DSH,
                display_name=model.get("name"),
                api_protocol=api,
                context_length=model.get("contextWindow", default_ctx),
                max_output_tokens=model.get("maxTokens", default_max),
            ))
    default = data.get("agent-default-model") or {}
    default_provider = default.get("provider")
    default_name = default.get("model")
    default_model: tuple[str, str] | None = (
        (str(default_provider), str(default_name)) if default_provider and default_name else None)
    return AppSnapshot(
        app=SourceKind.DSH,
        path=str(path),
        source_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        entries=tuple(entries),
        default_model=default_model,
        problems=tuple(problems),
        provider_ids=tuple(sorted(root)),
    )


def read_hermes_config(path: Path) -> AppSnapshot:
    """Parse Hermes ``config.yaml`` (model + providers layers)."""
    text = _read_text(path, "hermes")
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"hermes config is not valid YAML: {exc}") from exc
    top = data.get("model") or {}
    providers = data.get("providers") or {}
    problems: list[str] = []
    entries: list[ModelEntry] = []
    default_max = top.get("max_tokens")
    for provider_id, provider in sorted(providers.items()):
        if not isinstance(provider, dict):
            problems.append(f"provider {provider_id!r} is not a mapping; skipped")
            continue
        base_url = provider.get("base_url")
        if not base_url:
            problems.append(f"provider {provider_id!r} has no base_url; skipped")
            continue
        auth_ref = None
        headers = provider.get("extra_headers") or {}
        for header, value in sorted(headers.items()):
            lowered = header.lower()
            if lowered in {"authorization", "x-api-key", "api-key"}:
                auth_ref = f"header:{header}"
        for model_id, model in sorted((provider.get("models") or {}).items()):
            ctx = (model or {}).get("context_length") if isinstance(model, dict) else None
            if ctx is None:
                problems.append(f"hermes {provider_id}/{model_id}: no context_length; kept with None")
            entries.append(_entry(
                provider_id=provider_id,
                model_id=model_id,
                base_url=base_url,
                source=SourceKind.HERMES,
                context_length=ctx,
                max_output_tokens=default_max,
                authentication_reference=auth_ref,
            ))
    provider_ref = str(top.get("provider") or "")
    provider_id = provider_ref.removeprefix("custom:")
    default_name = top.get("default")
    default_model: tuple[str, str] | None = (
        (provider_id, str(default_name)) if provider_id and default_name else None)
    top_context = top.get("context_length")
    if not (isinstance(top_context, int) and not isinstance(top_context, bool) and top_context > 0):
        top_context = None
    top_base = top.get("base_url")
    if not (isinstance(top_base, str) and top_base.startswith(("http://", "https://"))):
        top_base = None
    return AppSnapshot(
        app=SourceKind.HERMES,
        path=str(path),
        source_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        entries=tuple(entries),
        default_model=default_model,
        problems=tuple(problems),
        provider_ids=tuple(sorted(providers)),
        top_level_context=top_context,
        top_level_base_url=top_base,
    )


def read_router_models(models_url: str, *, fetch: _FETCH) -> AppSnapshot:
    """Parse a gateway ``/v1/models`` response; ``fetch`` is injected."""
    try:
        payload = json.loads(fetch(models_url))
    except json.JSONDecodeError as exc:
        raise ValueError(f"router response is not valid JSON: {exc}") from exc
    except TypeError as exc:
        raise TypeError(f"router fetch returned non-text payload: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise TypeError("router response has no data list")
    base_url = models_url.removesuffix("/models")
    entries: list[ModelEntry] = []
    problems: list[str] = []
    for model in payload["data"]:
        model_id = model.get("id")
        if not model_id:
            problems.append("router model without id; skipped")
            continue
        status = ((model.get("status") or {}).get("value") or "unloaded").lower()
        if status == "loaded":
            availability = Availability.LOADED
        elif status == "unloaded":
            availability = Availability.REGISTERED
        else:
            availability = Availability.UNAVAILABLE
            problems.append(f"router model {model_id!r}: unknown status {status!r}")
        name = model.get("name") or model.get("display_name")
        entries.append(_entry(
            provider_id="router",
            model_id=model_id,
            base_url=base_url,
            source=SourceKind.ROUTER,
            display_name=name,
            availability=availability,
        ))
    return AppSnapshot(
        app=SourceKind.ROUTER,
        path=models_url,
        source_sha256=hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest(),
        entries=tuple(entries),
        problems=tuple(problems),
    )

# ---------------------------------------------------------------------------
# Hermes Desktop consumer state (persisted selections outside config.yaml)
# ---------------------------------------------------------------------------

_DESKTOP_KEY_PREFIX = "hermes.desktop.composer."
_DESKTOP_KEYS = ("provider", "model", "model-source")


@dataclass(frozen=True)
class DesktopSelection:
    """The manual composer pick persisted in Electron localStorage.

    ``source`` is the stored ``model-source`` marker (``manual`` when the user
    picked explicitly).  All fields stay ``None`` when the store does not
    report them; nothing is invented.
    """
    provider: str | None
    model: str | None
    source: str | None
    source_sha256: str
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class SessionModelRef:
    """One persisted session's stored model binding (state.db ``sessions``)."""
    session_id: str
    model: str | None
    provider: str | None
    base_url: str | None
    archived: bool
    profile_name: str | None = None
    # Verbatim ``model_config`` JSON, so a repair can preserve unrelated keys.
    model_config_raw: str | None = None


def _decode_chromium_value(data: bytes, pos: int) -> str | None:
    """Decode one Chromium localStorage value at *pos*.

    Layout is ``[length][0x01][utf-8 bytes]`` where *length* counts the marker
    plus the string.  Values longer than 127 bytes (multi-byte length) or with
    a foreign marker are reported as undecodable instead of guessed.
    """
    if pos + 1 >= len(data):
        return None
    length = data[pos]
    if length < 2 or length > 127:
        return None
    body = data[pos + 1:pos + 1 + length]
    if len(body) != length or body[:1] != b"\x01":
        return None
    try:
        return body[1:].decode("utf-8")
    except UnicodeDecodeError:
        return None


def read_hermes_desktop_selection(leveldb_dir: Path) -> DesktopSelection | None:
    """Read the Desktop's persisted composer selection from its leveldb store.

    Best effort by nature: compaction may have moved the winning write into a
    compressed table.  Scanned order is ``*.ldb`` (sorted) then ``*.log``
    (sorted) — the active write-ahead log carries the newest writes — and the
    last decodable occurrence of each key wins.  Returns ``None`` when the
    directory or any of the keys is absent.
    """
    if not leveldb_dir.is_dir():
        return None
    files = sorted(leveldb_dir.glob("*.ldb")) + sorted(leveldb_dir.glob("*.log"))
    if not files:
        return None
    found: dict[str, str] = {}
    problems: list[str] = []
    hasher = hashlib.sha256()
    for path in files:
        data = path.read_bytes()
        hasher.update(path.name.encode("utf-8"))
        hasher.update(data)
        for key in _DESKTOP_KEYS:
            full = (_DESKTOP_KEY_PREFIX + key).encode("utf-8")
            start = 0
            while True:
                index = data.find(full, start)
                if index < 0:
                    break
                after = index + len(full)
                # "...composer.model" is a prefix of "...composer.model-source".
                if key == "model" and data[after:after + 1] == b"-":
                    start = after
                    continue
                value = _decode_chromium_value(data, after)
                if value is None:
                    problems.append(f"{path.name}: undecodable value for {key}")
                else:
                    found[key] = value
                start = after
    if not found:
        return None
    return DesktopSelection(
        provider=found.get("provider"),
        model=found.get("model"),
        source=found.get("model-source"),
        source_sha256=hasher.hexdigest(),
        problems=tuple(problems),
    )


def read_hermes_sessions(db_path: Path) -> tuple[SessionModelRef, ...]:
    """Read every persisted session's model binding from Hermes ``state.db``.

    Read-only (``mode=ro``); a database without a ``sessions`` table yields
    no references.  ``model_config`` is JSON; when it is absent or unparseable
    the plain ``model`` column is reported and the provider stays ``None``.
    """
    if not db_path.is_file():
        raise FileNotFoundError(f"hermes state db not found: {db_path}")
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        has_table = con.execute(
            "select 1 from sqlite_master where type='table' and name='sessions'"
        ).fetchone()
        if not has_table:
            return ()
        rows = con.execute(
            "select id, model, model_config, archived, profile_name from sessions"
        ).fetchall()
    finally:
        con.close()
    refs: list[SessionModelRef] = []
    for session_id, model, model_config, archived, profile_name in rows:
        provider: str | None = None
        base_url: str | None = None
        effective = model if isinstance(model, str) else None
        raw = model_config if isinstance(model_config, str) and model_config.strip() else None
        if raw is not None:
            try:
                parsed = json.loads(model_config)
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                if isinstance(parsed.get("model"), str):
                    effective = parsed["model"]
                if isinstance(parsed.get("provider"), str):
                    provider = parsed["provider"]
                if isinstance(parsed.get("base_url"), str):
                    base_url = parsed["base_url"]
        refs.append(SessionModelRef(
            session_id=str(session_id),
            model=effective,
            provider=provider,
            base_url=base_url,
            archived=bool(archived),
            profile_name=str(profile_name) if isinstance(profile_name, str) else None,
            model_config_raw=raw,
        ))
    return tuple(refs)
