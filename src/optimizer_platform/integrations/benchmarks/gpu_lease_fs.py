"""GPU lease filesystem integration: atomic flock acquisition with durable metadata.

The lock file carries the kernel flock (released automatically when the
holder dies, which is what makes crash recovery bounded), and a sibling JSON
file records the holder identity and expiry for observability and stale
detection.  Policy lives in :mod:`optimizer_platform.modules.benchmarks.gpu_lease`;
this layer only supplies observations and performs the atomic operations.
Probes are injectable so CPU-only tests drive real flock on tmp_path.
"""
from __future__ import annotations

import fcntl
import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from optimizer_platform.modules.benchmarks.gpu_lease import (
    REFUSE,
    TAKEOVER,
    AcquireDecision,
    LeaseHolder,
    LeaseObservation,
    decide_acquire,
    revalidate_before_stop,
)

from .host_probe import LeaseState, ProcessIdentity, lease_state

MetadataReader = Callable[[Path], dict[str, Any] | None]


class LeaseError(RuntimeError):
    """Raised when the lease cannot be observed or renewed in its current state."""


@dataclass(frozen=True)
class AcquireResult:
    acquired: bool
    decision: AcquireDecision


class GpuLease:
    """Exclusive GPU lease over one lock path, held for the process lifetime.

    ``acquire`` is atomic: a non-blocking flock decides ownership before any
    metadata is written, and a refused acquisition never leaves the lock
    taken.  ``release`` is the only way ownership ends while alive; a crash
    leaves stale metadata that the domain policy recovers in bounded ways.
    """

    def __init__(
        self,
        lock_path: str | Path,
        metadata_path: str | Path,
        *,
        ttl: float,
        campaign: str,
        time_fn: Callable[[], float] = time.time,
        process_read: Callable[[int], ProcessIdentity | None] | None = None,
        lease_probe: Callable[[str | Path], LeaseState] | None = None,
    ) -> None:
        self._lock = Path(lock_path)
        self._meta = Path(metadata_path)
        self._ttl = float(ttl)
        self._campaign = campaign
        self._time = time_fn
        self._process_read = process_read or _live_process
        self._lease_probe = lease_probe or (
            lambda p: lease_state(p)
        )
        self._fd: int | None = None
        self._holder: LeaseHolder | None = None

    # ------------------------------------------------------------ acquisition

    def acquire(self, *, wedged_verdict: bool = False) -> AcquireResult:
        if self._fd is not None:
            return self._reacquire(wedged_verdict=wedged_verdict)
        self._lock.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._lock), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return self._contested(wedged_verdict=wedged_verdict)
        # We hold the flock; decide against durable metadata before claiming.
        try:
            meta = self._read_metadata()
        except LeaseError as exc:
            os.close(fd)
            return AcquireResult(False, AcquireDecision(
                False, REFUSE, f"lease metadata corrupt: {exc}; refusing"))
        observation = LeaseObservation("FREE", (), meta)
        decision = decide_acquire(
            observation, now=self._time(), self_pid=os.getpid(), ttl=self._ttl,
            holder_alive=self._holder_alive, wedged_verdict=wedged_verdict)
        if not decision.allowed:
            os.close(fd)  # refuse without leaving the lock taken
            return AcquireResult(False, decision)
        self._fd = fd
        self._holder = self._new_holder()
        self._write_metadata(self._holder)
        return AcquireResult(True, decision)

    def _reacquire(self, *, wedged_verdict: bool) -> AcquireResult:
        assert self._holder is not None
        try:
            meta = self._read_metadata()
        except LeaseError as exc:
            return AcquireResult(False, AcquireDecision(
                False, REFUSE, f"lease metadata corrupt: {exc}; refusing"))
        observation = LeaseObservation("HELD", (os.getpid(),), meta)
        decision = decide_acquire(
            observation, now=self._time(), self_pid=os.getpid(), ttl=self._ttl,
            holder_alive=self._holder_alive, wedged_verdict=wedged_verdict)
        if not decision.allowed:
            return AcquireResult(False, decision)
        self._holder = self._new_holder()  # refresh expiry, same process
        self._write_metadata(self._holder)
        return AcquireResult(True, decision)

    def _contested(self, *, wedged_verdict: bool) -> AcquireResult:
        state = self._lease_probe(self._lock)
        try:
            meta = self._read_metadata()
        except LeaseError as exc:
            return AcquireResult(False, AcquireDecision(
                False, REFUSE, f"lease metadata corrupt: {exc}; refusing"))
        observation = LeaseObservation(state.state, tuple(state.holders), meta)
        decision = decide_acquire(
            observation, now=self._time(), self_pid=os.getpid(), ttl=self._ttl,
            holder_alive=self._holder_alive, wedged_verdict=wedged_verdict)
        if decision.allowed and decision.action == TAKEOVER:
            # The holder may have released between probe and now: retry once.
            fd = os.open(str(self._lock), os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                return AcquireResult(False, AcquireDecision(
                    False, REFUSE,
                    "takeover raced: the holder reclaimed the lease first"))
            meta = self._read_metadata_safe()
            observation = LeaseObservation("FREE", (), meta)
            decision = decide_acquire(
                observation, now=self._time(), self_pid=os.getpid(), ttl=self._ttl,
                holder_alive=self._holder_alive, wedged_verdict=wedged_verdict)
            if not decision.allowed:
                os.close(fd)
                return AcquireResult(False, decision)
            self._fd = fd
            self._holder = self._new_holder()
            self._write_metadata(self._holder)
            return AcquireResult(True, decision)
        if decision.allowed:
            # Allowed without a flock in hand cannot be honored: refuse safely.
            return AcquireResult(False, AcquireDecision(
                False, REFUSE,
                f"contradictory observation ({decision.reason}); refusing"))
        return AcquireResult(False, decision)

    # ------------------------------------------------------------ lifecycle

    def release(self) -> None:
        """End ownership cleanly: drop metadata, then the kernel flock."""
        if self._fd is None:
            return
        os.close(self._fd)
        self._fd = None
        self._holder = None
        try:
            self._meta.unlink(missing_ok=True)
        except OSError:
            pass

    def renew(self) -> bool:
        """Extend expiry within a bounded TTL; refused when not holding."""
        if self._fd is None or self._holder is None:
            raise LeaseError("renew refused: lease not held")
        self._holder = self._new_holder()
        self._write_metadata(self._holder)
        return True

    def observe(self) -> LeaseObservation:
        """Current observation for revalidation before destructive actions."""
        state = self._lease_probe(self._lock)
        meta = self._read_metadata()  # corrupt metadata raises LeaseError
        return LeaseObservation(state.state, tuple(state.holders), meta)

    def revalidate_before_stop(self, expected: LeaseHolder) -> tuple[bool, str]:
        ok, reason = revalidate_before_stop(
            self.observe(), expected=expected, holder_alive=self._holder_alive)
        return ok, reason

    @property
    def holder(self) -> LeaseHolder | None:
        """The identity we recorded on acquisition, for revalidation."""
        return self._holder

    # ------------------------------------------------------------ internals

    def _new_holder(self) -> LeaseHolder:
        proc = self._process_read(os.getpid())
        now = self._time()
        return LeaseHolder(
            pid=os.getpid(),
            ppid=proc.ppid if proc else os.getppid(),
            starttime=proc.starttime if proc else 0,
            cgroup=proc.cgroup if proc else None,
            exe=proc.exe if proc else None,
            campaign=self._campaign,
            acquired_at=now,
            expires_at=now + self._ttl,
        )

    def _holder_alive(self, holder: LeaseHolder) -> bool:
        proc = self._process_read(holder.pid)
        if proc is None:
            return False
        return proc.same_process(
            ProcessIdentity(holder.pid, holder.ppid, holder.starttime,
                            holder.cgroup, holder.exe))

    def _read_metadata(self) -> LeaseHolder | None:
        try:
            text = self._meta.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise LeaseError(f"cannot read {self._meta}: {exc}") from exc
        if not text.strip():
            return None
        try:
            return LeaseHolder.from_dict(json.loads(text))
        except (ValueError, KeyError, TypeError) as exc:
            raise LeaseError(f"{self._meta}: {exc}") from exc

    def _read_metadata_safe(self) -> LeaseHolder | None:
        try:
            return self._read_metadata()
        except LeaseError:
            return None

    def _write_metadata(self, holder: LeaseHolder) -> None:
        tmp = self._meta.with_name(self._meta.name + ".tmp")
        payload = json.dumps(holder.to_dict(), sort_keys=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._meta)


def _live_process(pid: int) -> ProcessIdentity | None:
    from optimizer_platform.integrations.benchmarks.host_probe import read_process
    return read_process(pid)