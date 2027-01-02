"""Execution request/result DTOs and complete cost accounting categories."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

COST_CATEGORIES = (
    "target_agent",
    "candidate_generation",
    "reflection",
    "judge",
    "retries",
    "local_compute",
)

# A sentinel, rather than a false-y number, makes an explicit non-applicable
# category distinguishable from both measured zero and an unmeasured value.
NOT_APPLICABLE = "NOT_APPLICABLE"
CostValue = int | None | str


_SECRET_ASSIGNMENT = re.compile(r"(?i)(api[_-]?key|token|password|secret)(\s*=\s*)\S+")
_SECRET_FLAG = re.compile(r"(?i)(--(?:api[_-]?key|token|password|secret))(\s+)\S+")
_SENSITIVE_KEY = re.compile(r"(?i)(api[_-]?key|token|password|secret|credential)")


def _redact_text(value: str, limit: int = 4000) -> str:
    value = _SECRET_ASSIGNMENT.sub(r"\1\2[REDACTED]", value)
    value = _SECRET_FLAG.sub(r"\1\2[REDACTED]", value)
    return value[:limit]


def redact_config(value: Any) -> Any:
    """Return a persistent metadata copy without credential values."""

    if isinstance(value, Mapping):
        return {
            key: "[REDACTED]"
            if isinstance(key, str) and _SENSITIVE_KEY.search(key)
            else redact_config(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_config(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    return value


@dataclass(frozen=True)
class CostBreakdown:
    """Per-category micro-USD costs with explicit coverage semantics.

    ``0`` is measured zero, ``NOT_APPLICABLE`` is an explicit declaration that
    a category does not occur, and ``None`` is unknown/unmeasured.  The default
    constructor therefore does not claim that omitted categories are free.
    Categories are disjoint: retry charges belong only to ``retries`` and must
    not also be included in target-agent or candidate-generation totals.
    """

    target_agent: CostValue = None
    candidate_generation: CostValue = None
    reflection: CostValue = None
    judge: CostValue = None
    retries: CostValue = None
    local_compute: CostValue = None

    def __post_init__(self) -> None:
        for category in COST_CATEGORIES:
            value = getattr(self, category)
            if value is None or value == NOT_APPLICABLE:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(
                    f"{category} cost must be a non-negative integer, None, or NOT_APPLICABLE"
                )

    def total(self) -> int | None:
        values = [getattr(self, category) for category in COST_CATEGORIES]
        if any(value is None for value in values):
            return None
        return sum(0 if value == NOT_APPLICABLE else value for value in values)

    @property
    def unknown_categories(self) -> tuple[str, ...]:
        return tuple(
            category for category in COST_CATEGORIES if getattr(self, category) is None
        )

    def is_complete(self) -> bool:
        """Whether every required category has an explicit coverage value."""

        return not self.has_unknown()

    @property
    def total_cost(self) -> int | None:
        return self.total()

    def has_unknown(self) -> bool:
        return any(getattr(self, category) is None for category in COST_CATEGORIES)

    @classmethod
    def from_total(cls, total_micro_usd: int | None) -> CostBreakdown:
        """Declare only the target-agent total; other categories remain unknown.

        Callers must explicitly declare categories that are not applicable or
        provide their measured costs instead of inferring them from the total.
        """

        if total_micro_usd is None:
            return cls()
        if (
            isinstance(total_micro_usd, bool)
            or not isinstance(total_micro_usd, int)
            or total_micro_usd < 0
        ):
            raise ValueError("total cost must be a non-negative integer or None")
        return cls(target_agent=total_micro_usd)


class ExecutionNotStarted(Exception):
    """The adapter guarantees that the external execution never began.

    Raise this only when no request can have been accepted or billed (for
    example, connection refused).  A lost response or a timeout after sending
    is uncertain and must not use this type.
    """


class ExecutionReconciliationRequired(RuntimeError):
    """An intent exists but its outcome is unavailable; do not dispatch again."""


@dataclass(frozen=True)
class ExecutionRequest:
    config_hash: str
    task_revision: str
    environment_revision: str
    idempotency_key: str
    reservation_id: str | None = None
    attempt: int = 1
    config: Mapping[str, Any] | None = None
    task: Mapping[str, Any] | None = None
    verifier_revision: str | None = None


@dataclass(frozen=True)
class ExecutionIntent:
    experiment_id: str
    trial_id: str
    reservation_id: str
    request: ExecutionRequest
    dispatch_state: str = "PENDING"

    def __post_init__(self) -> None:
        if self.dispatch_state not in {
            "PENDING",
            "DISPATCHING",
            "DISPATCHED",
            "COMPLETED",
            "UNCERTAIN",
            "START_FAILED",
        }:
            raise ValueError("invalid execution intent state")
        if self.request.reservation_id != self.reservation_id:
            raise ValueError("execution intent reservation mismatch")


@dataclass(frozen=True)
class ExecutionResult:
    config_hash: str = ""
    task_revision: str = ""
    environment_revision: str = ""
    terminal_status: str = "SUCCEEDED"
    evidence_refs: tuple[str, ...] = ()
    cost_breakdown: CostBreakdown = field(
        default_factory=lambda: CostBreakdown.from_total(None)
    )
    output: Any = None
    idempotency_key: str = ""
    reservation_id: str | None = None
    execution_state: str = "COMPLETED"  # COMPLETED | RUNNING | UNCERTAIN
    billing_state: str = "REPORTED"  # REPORTED | UNKNOWN | UNCERTAIN | SETTLED
    verifier_revision: str | None = None
    config: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "evidence_refs", tuple(self.evidence_refs))
        if self.execution_state not in {"COMPLETED", "RUNNING", "UNCERTAIN"}:
            raise ValueError("invalid execution_state")
        if self.billing_state not in {"REPORTED", "UNKNOWN", "UNCERTAIN", "SETTLED"}:
            raise ValueError("invalid billing_state")

    @property
    def cost_micro_usd(self) -> int | None:
        return self.cost_breakdown.total()

    @property
    def requires_reconciliation(self) -> bool:
        return (
            self.execution_state != "COMPLETED"
            or self.billing_state in {"UNKNOWN", "UNCERTAIN"}
            or self.cost_breakdown.has_unknown()
        )

    def is_terminal(self) -> bool:
        return self.execution_state == "COMPLETED" and self.terminal_status in {
            "SUCCEEDED",
            "FAILED",
            "TIMED_OUT",
            "CANCELLED",
        }
