"""Serializable, SDK-independent benchmark configuration and evidence."""

from __future__ import annotations

import math
import re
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
