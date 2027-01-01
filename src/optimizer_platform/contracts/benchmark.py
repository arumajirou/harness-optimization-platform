"""Serializable, SDK-independent benchmark configuration and evidence."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse


@dataclass(frozen=True)
class BenchmarkConfig:
    suite: str
    run_id: str
    revision: str
    model: str
    task_ids: tuple[str, ...]
    output_dir: str
    endpoint: str = "http://127.0.0.1:19091/v1"
    timeout_seconds: float = 36000
    request_timeout_seconds: float = 180
    max_output_tokens: int = 16384
    temperature: float = 0.0
    reasoning_effort: str | None = None
    dataset: str | None = None
    source_dir: str | None = None
    samples: str | None = None
    native_python: str | None = None
    executable: str | None = None
    dataset_name: str | None = None
    agent: str = "opencode"
    agent_version: str | None = None
    judge_model: str | None = None
    judge_endpoint: str | None = None
    prompt_template: str | None = None
    category: str | None = None
    metric: str | None = None
    allow_model_calls: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> BenchmarkConfig:
        if not isinstance(value, Mapping):
            raise ValueError("benchmark config must be an object")
        unknown = set(value) - {f.name for f in fields(cls)}
        if unknown:
            raise ValueError(f"unknown benchmark settings: {sorted(unknown)}")
        data = dict(value)
        ids = data.get("task_ids")
        if not isinstance(ids, (list, tuple)):
            raise ValueError("task_ids must be an explicit list")
        data["task_ids"] = tuple(ids)
        try:
            config = cls(**data)
        except TypeError as exc:
            raise ValueError(str(exc)) from exc
        config.validate()
        return config

    def validate(self) -> None:
        for name in ("suite", "revision", "model", "output_dir"):
            if (
                not isinstance(getattr(self, name), str)
                or not getattr(self, name).strip()
            ):
                raise ValueError(f"{name} is required")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,119}", self.run_id):
            raise ValueError("run_id must be a safe directory name")
        if self.revision.lower() in {
            "main",
            "master",
            "latest",
            "head",
            "train",
            "test",
        }:
            raise ValueError("a pinned dataset/task revision is required")
        if (
            not self.task_ids
            or any(
                not isinstance(t, str) or not t or any(c in t for c in "*?[]\x00")
                for t in self.task_ids
            )
            or len(set(self.task_ids)) != len(self.task_ids)
        ):
            raise ValueError("task_ids must be non-empty unique explicit identifiers")
        for name in ("timeout_seconds", "request_timeout_seconds"):
            n = getattr(self, name)
            if (
                isinstance(n, bool)
                or not isinstance(n, (int, float))
                or not math.isfinite(n)
                or n <= 0
            ):
                raise ValueError(f"{name} must be finite and positive")
        if (
            isinstance(self.max_output_tokens, bool)
            or not isinstance(self.max_output_tokens, int)
            or self.max_output_tokens < 1
        ):
            raise ValueError("max_output_tokens must be a positive integer")
        if (
            isinstance(self.temperature, bool)
            or not isinstance(self.temperature, (int, float))
            or not math.isfinite(self.temperature)
            or not 0 <= self.temperature <= 2
        ):
            raise ValueError("temperature must be between 0 and 2")
        for endpoint in (self.endpoint, self.judge_endpoint):
            if endpoint is None:
                continue
            parsed = urlparse(endpoint)
            if (
                parsed.scheme not in {"http", "https"}
                or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "benchmark model endpoint must be credential-free loopback HTTP(S)"
                )
        if not isinstance(self.allow_model_calls, bool):
            raise ValueError("allow_model_calls must be boolean")
        if self.reasoning_effort not in {
            None,
            "none",
            "low",
            "medium",
            "high",
            "xhigh",
        }:
            raise ValueError("unsupported reasoning_effort")
        if not isinstance(self.metadata, dict):
            raise ValueError("metadata must be an object")
        if any(
            any(
                s in str(k).lower()
                for s in ("secret", "password", "api_key", "authorization")
            )
            for k in self.metadata
        ):
            raise ValueError("credentials do not belong in benchmark metadata")

    @property
    def run_dir(self) -> Path:
        return Path(self.output_dir).expanduser().resolve() / self.run_id

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TaskScore:
    task_id: str
    score: float | None
    error: str | None = None
    usage: dict[str, int] | None = None
    cost_micro_usd: int | None = None
    evidence: str | None = None

    def __post_init__(self) -> None:
        if not self.task_id:
            raise ValueError("task_id is required")
        if self.score is not None and (
            isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not math.isfinite(self.score)
            or not 0 <= self.score <= 1
        ):
            raise ValueError("score must be a finite number between zero and one")
        if self.cost_micro_usd is not None and (
            isinstance(self.cost_micro_usd, bool)
            or not isinstance(self.cost_micro_usd, int)
            or self.cost_micro_usd < 0
        ):
            raise ValueError("cost_micro_usd must be a nonnegative integer or unknown")

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "TaskScore":
        payload = {k: v for k, v in data.items() if k != "schema_version"}
        return cls(**payload)


@dataclass(frozen=True)
class BenchmarkResult:
    suite: str
    run_id: str
    revision: str
    model: str
    status: str
    expected: int
    completed: int
    metrics: dict[str, float]
    tasks: tuple[TaskScore, ...]
    reasons: tuple[str, ...] = ()
    cost_micro_usd: int | None = None
    elapsed_seconds: float | None = None

    def to_payload(self) -> dict[str, Any]:
        return {"schema_version": 1, **asdict(self)}

    @classmethod
    def from_payload(cls, data: dict[str, Any]) -> "BenchmarkResult":
        payload = {k: v for k, v in data.items() if k != "schema_version"}
        payload["tasks"] = tuple(TaskScore.from_payload(t) for t in payload.get("tasks", ()))
        return cls(**payload)


@dataclass(frozen=True)
class ProvenanceRecord:
    """One provenance axis (dataset/model/engine/environment), revision-bound."""

    kind: str
    name: str
    revision: str
    uri: str | None = None
    sha256: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in {"dataset", "model", "engine", "environment"}:
            raise ValueError(f"unknown provenance kind: {self.kind}")
        for value in (self.name, self.revision):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("provenance name/revision required")

    def to_payload(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BenchmarkProvenance:
    """All four provenance axes must be present (fail closed)."""

    records: tuple[ProvenanceRecord, ...]

    def __post_init__(self) -> None:
        kinds = {r.kind for r in self.records}
        missing = {"dataset", "model", "engine", "environment"} - kinds
        if missing:
            raise ValueError(f"provenance missing kinds: {sorted(missing)}")

    def to_payload(self) -> dict[str, Any]:
        return {"schema_version": 1, "records": [r.to_payload() for r in self.records]}


@dataclass(frozen=True)
class RunManifest:
    """Reproducible run manifest embedding the existing config/result schemas."""

    config: BenchmarkConfig
    provenance: BenchmarkProvenance
    result: BenchmarkResult | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "config": self.config.to_payload(),
            "provenance": self.provenance.to_payload(),
            "result": self.result.to_payload() if self.result else None,
        }

    def manifest_sha256(self) -> str:
        blob = json.dumps(self.payload(), sort_keys=True, default=str).encode()
        return hashlib.sha256(blob).hexdigest()

    def write_atomic(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".manifest-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as handle:
                json.dump(self.payload(), handle, indent=2, sort_keys=True)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


@dataclass(frozen=True)
class AdapterSpec:
    """Benchmark adapter contract. repo/revision/license stay None until investigated."""

    name: str
    repo: str | None
    revision: str | None
    license: str | None
    deps: tuple[str, ...] = ()
    offline_supported: bool = False
    live_required: bool = True
    status: str = "INVESTIGATION_REQUIRED"


ADAPTER_CATALOG: tuple[AdapterSpec, ...] = tuple(
    AdapterSpec(name=n, repo=None, revision=None, license=None)
    for n in (
        "evalscope",
        "aiperf",
        "inspect_ai",
        "harbor",
        "evalplus",
        "bfcl",
        "ruler",
        "helmet",
    )
)


def normalize_adapter_payload(raw: Mapping[str, Any]) -> dict[str, Any]:
    """B03 ingestion: require 4-axis provenance + numeric metrics; fail closed."""
    prov = raw.get("provenance") if isinstance(raw, Mapping) else None
    if not isinstance(prov, Mapping):
        raise ValueError("provenance required")
    missing = {"dataset", "model", "engine", "environment"} - set(prov)
    if missing:
        raise ValueError(f"provenance missing kinds: {sorted(missing)}")
    for kind in ("dataset", "model", "engine", "environment"):
        rec = prov[kind]
        if not isinstance(rec, Mapping) or not rec.get("name") or not rec.get("revision"):
            raise ValueError(f"provenance {kind} requires name+revision")
    metrics = raw.get("metrics")
    if not isinstance(metrics, Mapping):
        raise ValueError("metrics required")
    return {"provenance": dict(prov), "metrics": {k: float(v) for k, v in metrics.items()}}
