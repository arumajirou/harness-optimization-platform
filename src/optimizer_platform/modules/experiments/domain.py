"""Experiments context: budget reservation and trial lifecycle."""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class BudgetError(Exception):
    pass


class TrialError(Exception):
    pass


class TrialStatus(str, Enum):
    PENDING = "PENDING"
    RESERVED = "RESERVED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    CANCELLED = "CANCELLED"


TERMINAL = {TrialStatus.SUCCEEDED, TrialStatus.FAILED, TrialStatus.TIMED_OUT, TrialStatus.CANCELLED}


@dataclass
class Budget:
    """Atomic micro-USD budget: reserved + settled must stay <= limit."""

    limit_micro_usd: int
    currency: str = "USD"
    _reserved: dict[str, int] = field(default_factory=dict)
    _settled: int = 0
    _unknown: set[str] = field(default_factory=set)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    def __post_init__(self) -> None:
        if self.limit_micro_usd < 0:
            raise BudgetError("budget limit must be non-negative")
        if self.currency != "USD":
            raise BudgetError(f"unsupported currency {self.currency!r}")

    @property
    def reserved_total(self) -> int:
        with self._lock:
            return sum(self._reserved.values())

    @property
    def settled_total(self) -> int:
        with self._lock:
            return self._settled

    def reserve(self, *args: Any) -> str:
        """Reserve atomically.

        Both the original ``reserve(amount)`` domain API and the port form
        ``reserve(experiment_id, amount)`` are accepted.  The experiment id is
        metadata for the in-memory implementation; SQLite persists it.
        """

        if len(args) == 1:
            amount_micro_usd = args[0]
        elif len(args) == 2:
            _experiment_id, amount_micro_usd = args
        else:
            raise TypeError("reserve expects amount or experiment_id and amount")
        if isinstance(amount_micro_usd, bool) or not isinstance(amount_micro_usd, int) or amount_micro_usd <= 0:
            raise BudgetError("reservation must be a positive integer")
        with self._lock:
            current = sum(self._reserved.values()) + self._settled
            if current + amount_micro_usd > self.limit_micro_usd:
                raise BudgetError("reservation exceeds budget limit")
            reservation_id = uuid.uuid4().hex
            self._reserved[reservation_id] = amount_micro_usd
            self._unknown.discard(reservation_id)
            return reservation_id

    def settle(self, reservation_id: str, actual_micro_usd: int | None) -> None:
        if actual_micro_usd is None:
            self.hold_unknown(reservation_id)
            return
        if isinstance(actual_micro_usd, bool) or not isinstance(actual_micro_usd, int) or actual_micro_usd < 0:
            raise BudgetError("actual cost must be a non-negative integer or unknown")
        with self._lock:
            if reservation_id not in self._reserved:
                raise BudgetError("unknown reservation")
            reserved = self._reserved[reservation_id]
            other_open = sum(self._reserved.values()) - reserved
            new_settled = self._settled + actual_micro_usd
            # Check before mutating anything.  An over-reservation actual cost
            # is allowed only when the experiment's total limit still holds.
            if new_settled + other_open > self.limit_micro_usd:
                raise BudgetError("actual cost exceeds experiment budget limit")
            del self._reserved[reservation_id]
            self._unknown.discard(reservation_id)
            self._settled = new_settled

    def hold_unknown(self, reservation_id: str, reason: str = "unknown_billing") -> None:
        """Keep an open reservation when billing or execution is uncertain."""

        with self._lock:
            if reservation_id not in self._reserved:
                raise BudgetError("unknown reservation")
            self._unknown.add(reservation_id)

    def snapshot(self, experiment_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            open_reservations = list(self._reserved)
            return {
                "settled_total": self._settled,
                "open_total": sum(self._reserved.values()),
                "open_reservations": open_reservations,
                "unknown_reservations": [rid for rid in open_reservations if rid in self._unknown],
                "limit_micro_usd": self.limit_micro_usd,
            }


@dataclass
class Trial:
    trial_id: str
    experiment_id: str
    candidate_hash: str
    task_revision: str
    attempt: int
    idempotency_key: str
    status: TrialStatus = TrialStatus.PENDING
    reserved_cost: int = 0
    actual_cost: int | None = None

    def finalize(self, status: TrialStatus, actual_cost: int | None = None) -> None:
        if self.status in TERMINAL:
            raise TrialError(f"trial {self.trial_id} already finalized as {self.status.value}")
        if status not in TERMINAL:
            raise TrialError("finalize requires a terminal status")
        self.status = status
        self.actual_cost = actual_cost