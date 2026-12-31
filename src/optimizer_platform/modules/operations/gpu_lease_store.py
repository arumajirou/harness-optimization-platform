"""Persistent GPU lease manager: fencing tokens across supervisor processes.

Composes the in-process ``Lease`` shape from :mod:`model_residency` with an
injectable :class:`LeaseStore` (SQLite in production, fakes in tests). The
store is the source of truth: every operation reloads, sweeps expired
(non-in-use) records, and enforces the exclusive single-GPU-writer budget.
A record whose ``epoch`` moved on (takeover) rejects the old holder — the
fencing property from runtime hardening ADR-RH-002.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from typing import Protocol

from .model_residency import Clock, Lease, LeaseDenied, LeaseWaitTimeout, _monotonic


@dataclass(frozen=True)
class LeaseRecord:
    token: int
    model: str
    vram_mib: int
    owner: str | None
    expires_at: float
    in_use: bool
    epoch: int
    # RT03 spec fields (Issue #60 §3 GpuLease contract)
    gpu_uuid: str = "gpu-0"
    request_id: str | None = None
    boot_id: str = "boot-unknown"
    issued_at: float = 0.0
    heartbeat_at: float = 0.0
    state: str = "leased"


@dataclass
class FencedLease(Lease):
    epoch: int = 0
    heartbeat_at: float = 0.0


class LeaseStore(Protocol):
    def load(self) -> list[LeaseRecord]: ...
    def put(self, record: LeaseRecord) -> None: ...
    def delete(self, token: int, epoch: int) -> bool: ...
    def next_epoch(self) -> int: ...
    def takeover_stale(self, now: float) -> list[LeaseRecord]: ...


class PersistentGpuLease:
    """Exclusive GPU lease backed by a shared store; bounded wait, fencing."""

    def __init__(
        self,
        store: LeaseStore,
        *,
        budget_mib: int,
        ttl_seconds: float,
        clock: Clock = _monotonic,
        poll_seconds: float = 0.01,
    ) -> None:
        if budget_mib <= 0:
            raise ValueError("budget_mib must be positive")
        self._store = store
        self._budget = budget_mib
        self._ttl = ttl_seconds
        self._clock = clock
        self._poll = poll_seconds
        self._issued: dict[int, int] = {}  # token -> epoch issued by this instance

    def takeover_stale(self, now: float) -> list[LeaseRecord]:
        """Reclaim expired non-in-use records (crash recovery entry point)."""
        return self._store.takeover_stale(now)

    # -- internals --

    def _swept(self, now: float) -> list[LeaseRecord]:
        records = self._store.load()
        active = []
        for rec in records:
            if rec.expires_at <= now and not rec.in_use:
                self._store.delete(rec.token, rec.epoch)
            else:
                active.append(rec)
        return active

    def _fenced(self, token: int) -> LeaseRecord | None:
        rec = next((r for r in self._store.load() if r.token == token), None)
        if rec is None:
            return None
        issued_epoch = self._issued.get(token)
        if issued_epoch is not None and issued_epoch != rec.epoch:
            raise LeaseDenied(f"stale epoch for token {token}: issued {issued_epoch}, store {rec.epoch}")
        return rec

    # -- public API --

    def acquire(
        self,
        model: str,
        vram_mib: int,
        *,
        owner: str | None = None,
        wait_seconds: float | None = None,
        gpu_uuid: str = "gpu-0",
        request_id: str | None = None,
        boot_id: str = "boot-unknown",
    ) -> FencedLease:
        if vram_mib <= 0:
            raise LeaseDenied(f"{model}: vram_mib must be positive")
        if wait_seconds is not None and wait_seconds <= 0:
            wait_seconds = None  # "do not wait": immediate denial when blocked
        deadline = None if wait_seconds is None else self._clock() + wait_seconds
        atomic = getattr(self._store, "try_acquire", None)
        if atomic is not None:
            # J-01 repair: stores with transaction-level serialization get an
            # atomic check-and-acquire (single BEGIN IMMEDIATE + DB invariant).
            return self._acquire_atomic(
                atomic, model, vram_mib, owner, gpu_uuid, request_id, boot_id, deadline
            )
        while True:
            now = self._clock()
            records = self._swept(now)
            used = sum(r.vram_mib for r in records)
            if records or used + vram_mib > self._budget:  # exclusive: single GPU writer
                if deadline is None:
                    raise LeaseDenied(f"{model} denied: exclusive lease held or budget {used}/{self._budget}")
                if self._clock() >= deadline:
                    raise LeaseWaitTimeout(f"{model} waited past bounded lease wait")
                time.sleep(self._poll)
                continue
            break
        epoch = self._store.next_epoch()
        issued = self._clock()
        record = LeaseRecord(
            token=epoch,
            model=model,
            vram_mib=vram_mib,
            owner=owner,
            expires_at=issued + self._ttl,
            in_use=False,
            epoch=epoch,
            gpu_uuid=gpu_uuid,
            request_id=request_id,
            boot_id=boot_id,
            issued_at=issued,
            heartbeat_at=issued,
            state="leased",
        )
        self._store.put(record)
        self._issued[epoch] = epoch
        return FencedLease(
            model=model,
            vram_mib=vram_mib,
            expires_at=record.expires_at,
            token=epoch,
            owner=owner,
            epoch=epoch,
            heartbeat_at=issued,
        )

    def _acquire_atomic(
        self,
        atomic,
        model: str,
        vram_mib: int,
        owner: str | None,
        gpu_uuid: str,
        request_id: str | None,
        boot_id: str,
        deadline: float | None,
    ) -> FencedLease:
        """Bounded wait loop around the store's transactional check-and-acquire."""
        while True:
            if vram_mib > self._budget:
                # budget can never be satisfied; mirror the legacy denial semantics
                if deadline is None:
                    raise LeaseDenied(f"{model} denied: budget {vram_mib}/{self._budget}")
                if self._clock() >= deadline:
                    raise LeaseWaitTimeout(f"{model} waited past bounded lease wait")
                time.sleep(self._poll)
                continue
            now = self._clock()
            busy_timeout = 5.0 if deadline is None else max(self._poll, min(5.0, deadline - now))
            candidate = LeaseRecord(
                token=0,
                model=model,
                vram_mib=vram_mib,
                owner=owner,
                expires_at=now + self._ttl,
                in_use=False,
                epoch=0,
                gpu_uuid=gpu_uuid,
                request_id=request_id,
                boot_id=boot_id,
                issued_at=now,
                heartbeat_at=now,
                state="leased",
            )
            record = atomic(candidate, now=now, busy_timeout_seconds=busy_timeout)
            if record is not None:
                self._issued[record.token] = record.epoch  # fencing generation consistency
                return FencedLease(
                    model=record.model,
                    vram_mib=record.vram_mib,
                    expires_at=record.expires_at,
                    token=record.token,
                    owner=record.owner,
                    epoch=record.epoch,
                    heartbeat_at=record.heartbeat_at,
                )
            if deadline is None:
                raise LeaseDenied(f"{model} denied: exclusive lease held or budget {vram_mib}/{self._budget}")
            if self._clock() >= deadline:
                raise LeaseWaitTimeout(f"{model} waited past bounded lease wait")
            time.sleep(self._poll)

    def renew(self, token: int) -> FencedLease:
        rec = self._fenced(token)
        if rec is None:
            raise LeaseDenied(f"token {token} unknown/expired")
        now = self._clock()
        rec = replace(rec, expires_at=now + self._ttl, heartbeat_at=now)
        self._store.put(rec)
        return FencedLease(
            model=rec.model,
            vram_mib=rec.vram_mib,
            expires_at=rec.expires_at,
            token=rec.token,
            owner=rec.owner,
            epoch=rec.epoch,
            heartbeat_at=rec.heartbeat_at,
        )

    def release(self, token: int, *, owner: str | None = None) -> None:
        rec = self._fenced(token)
        if rec is None:
            return  # idempotent
        if owner is not None and rec.owner is not None and rec.owner != owner:
            raise LeaseDenied(f"release by wrong owner {owner} for {rec.model}")
        self._store.delete(token, rec.epoch)
        self._issued.pop(token, None)

    def set_in_use(self, token: int, in_use: bool, *, owner: str | None = None) -> None:
        rec = self._fenced(token)
        if rec is None:
            return
        if owner is not None and rec.owner is not None and rec.owner != owner:
            raise LeaseDenied(f"in_use change by wrong owner {owner}")
        rec = replace(
            rec,
            in_use=in_use,
            expires_at=self._clock() + self._ttl if in_use else rec.expires_at,
        )
        self._store.put(rec)

    def active(self) -> dict[int, FencedLease]:
        now = self._clock()
        return {
            r.token: FencedLease(
                model=r.model,
                vram_mib=r.vram_mib,
                expires_at=r.expires_at,
                token=r.token,
                owner=r.owner,
                in_use=r.in_use,
                epoch=r.epoch,
                heartbeat_at=r.heartbeat_at,
            )
            for r in self._swept(now)
        }
