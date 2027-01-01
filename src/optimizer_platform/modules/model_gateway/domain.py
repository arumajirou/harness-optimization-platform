"""Canonical model registry domain for the unified local model gateway.

Pure logic: no SDK, no filesystem, no network.  Readers live in
:mod:`optimizer_platform.integrations.model_gateway` and inject what they
parse.  Identity rules follow the gateway mission: exact model IDs and
endpoint paths are preserved, credentials are referenced (env/header/path),
never stored as values, and every registry carries the SHA-256 of the
configuration sources it was built from.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}", re.IGNORECASE),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[A-Z0-9]{12,}"),
    re.compile(r"(api[_-]?key|secret|password|token)\s*[:=]\s*['\"]?[A-Za-z0-9/+_.-]{12,}", re.IGNORECASE),
)


def contains_secret_material(text: str) -> bool:
    """True when *text* looks like it carries a credential value.

    Deliberately conservative: references such as ``env:LOCAL_OPENAI_API_KEY``
    or ``header:X-Local-Context-Group`` never match, while common key shapes
    (sk-*, Bearer tokens, GitHub/STS tokens, ``api_key = <value>``) do.
    """
    return any(pattern.search(text) for pattern in _SECRET_PATTERNS)


class SourceKind(str, Enum):
    OPENCODE = "opencode"
    ROUTER = "router"
    DSH = "dsh"
    HERMES = "hermes"


class Availability(str, Enum):
    """Registered in a catalog, resident in the gateway, or neither."""

    REGISTERED = "registered"
    LOADED = "loaded"
    UNAVAILABLE = "unavailable"


class VerificationStatus(str, Enum):
    VERIFIED = "VERIFIED"
    PARTIALLY_VERIFIED = "PARTIALLY_VERIFIED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNVERIFIED = "UNVERIFIED"


@dataclass(frozen=True)
class ModelEntry:
    """One model as seen by one source, normalized to the registry shape."""

    provider_id: str
    model_id: str
    display_name: str
    base_url: str
    api_protocol: str
    context_length: int | None
    max_output_tokens: int | None
    modalities: tuple[str, ...]
    tool_call_support: bool | None
    reasoning_support: bool
    reasoning_effort_options: tuple[str, ...]
    quantization: str | None
    runtime: str | None
    adapter_id: str | None
    adapter_applied: bool | None
    authentication_reference: str | None
    availability: Availability
    verification_status: VerificationStatus
    source: SourceKind

    def __post_init__(self) -> None:
        _require_nonempty(self.provider_id, "provider_id")
        _require_nonempty(self.model_id, "model_id")
        _require_nonempty(self.base_url, "base_url")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError(f"base_url must be an http(s) URL: {self.base_url!r}")
        # None means "the source does not report it" — never invent a number.
        if self.context_length is not None and (
                not isinstance(self.context_length, int) or isinstance(self.context_length, bool)
                or self.context_length <= 0):
            raise ValueError(f"context_length must be a positive int or None: {self.context_length!r}")
        if self.max_output_tokens is not None and (
                not isinstance(self.max_output_tokens, int) or isinstance(self.max_output_tokens, bool)
                or self.max_output_tokens < 0):
            raise ValueError(f"max_output_tokens must be a non-negative int or None: {self.max_output_tokens!r}")
        object.__setattr__(self, "availability", Availability(self.availability))
        object.__setattr__(self, "verification_status", VerificationStatus(self.verification_status))
        object.__setattr__(self, "source", SourceKind(self.source))
        if self.authentication_reference is not None:
            _require_nonempty(self.authentication_reference, "authentication_reference")
            if contains_secret_material(self.authentication_reference):
                raise ValueError(
                    "authentication_reference must reference a credential "
                    "(env:/header:/path:), never carry a value"
                )
        object.__setattr__(self, "modalities", tuple(self.modalities))
        object.__setattr__(self, "reasoning_effort_options", tuple(self.reasoning_effort_options))

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "model_id": self.model_id,
            "display_name": self.display_name,
            "base_url": self.base_url,
            "api_protocol": self.api_protocol,
            "context_length": self.context_length,
            "max_output_tokens": self.max_output_tokens,
            "modalities": list(self.modalities),
            "tool_call_support": self.tool_call_support,
            "reasoning_support": self.reasoning_support,
            "reasoning_effort_options": list(self.reasoning_effort_options),
            "quantization": self.quantization,
            "runtime": self.runtime,
            "adapter_id": self.adapter_id,
            "adapter_applied": self.adapter_applied,
            "authentication_reference": self.authentication_reference,
            "availability": self.availability.value,
            "verification_status": self.verification_status.value,
            "source": self.source.value,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ModelEntry:
        payload = dict(data)
        for key in ("modalities", "reasoning_effort_options"):
            if key in payload and payload[key] is not None:
                payload[key] = tuple(payload[key])
        return cls(**payload)


@dataclass(frozen=True)
class Registry:
    """Normalized catalog: entries keyed by (source, model_id), source hashes."""

    entries: tuple[ModelEntry, ...] = ()
    sources: tuple[Mapping[str, Any], ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "entries", tuple(self.entries))
        object.__setattr__(self, "sources", tuple(self.sources))
        seen: set[tuple[str, str]] = set()
        for entry in self.entries:
            key = (entry.source.value, entry.model_id)
            if key in seen:
                raise ValueError(f"duplicate model_id {entry.model_id!r} in source {entry.source.value!r}")
            seen.add(key)

    def sorted_entries(self) -> tuple[ModelEntry, ...]:
        return tuple(sorted(self.entries, key=lambda e: (e.source.value, e.model_id)))

    def to_json(self) -> str:
        payload = {
            "schema_version": 1,
            "note": self.note,
            "sources": [dict(s) for s in sorted(self.sources, key=lambda s: str(s.get("path", "")))],
            "entries": [e.to_dict() for e in self.sorted_entries()],
        }
        return json.dumps(payload, sort_keys=True, ensure_ascii=False, indent=2)

    def canonical_hash(self) -> str:
        return hashlib.sha256(self.to_json().encode("utf-8")).hexdigest()

    @classmethod
    def from_json(cls, text: str) -> Registry:
        payload = json.loads(text)
        return cls(
            entries=tuple(ModelEntry.from_dict(e) for e in payload.get("entries", [])),
            sources=tuple(payload.get("sources", ())),
            note=payload.get("note", ""),
        )

    @classmethod
    def from_entries(
        cls,
        entries: Iterable[ModelEntry],
        sources: Iterable[Mapping[str, Any]] = (),
        note: str = "",
    ) -> Registry:
        return cls(entries=tuple(entries), sources=tuple(sources), note=note)


def _require_nonempty(value: str, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string: {value!r}")