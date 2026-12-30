"""Independent training request/result contracts.

Training is deliberately separate from candidate optimization and promotion.
Only references and parameters cross this boundary; datasets and model weights
are not serialized into these DTOs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any


@dataclass(frozen=True)
class TrainingRequest:
    candidate_hash: str
    dataset_ref: str
    parameters: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.candidate_hash, str) or not self.candidate_hash:
            raise ValueError("candidate_hash is required")
        if not isinstance(self.dataset_ref, str) or not self.dataset_ref:
            raise ValueError("dataset_ref is required")
        if not isinstance(self.parameters, Mapping):
            raise TypeError("training parameters must be a mapping")
        object.__setattr__(self, "parameters", MappingProxyType(dict(self.parameters)))


@dataclass(frozen=True)
class TrainingResult:
    training_id: str | None = None
    status: str = "NOT_RUN"  # NOT_RUN | RUNNING | SUCCEEDED | FAILED | CANCELLED
    model_ref: str | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        if self.status not in {
            "NOT_RUN",
            "RUNNING",
            "SUCCEEDED",
            "FAILED",
            "CANCELLED",
        }:
            raise ValueError(f"invalid training status: {self.status}")
        if self.status == "NOT_RUN" and self.training_id is not None:
            raise ValueError("NOT_RUN training must not have a training_id")
