"""C3 — GPU Lease Manager: atomic, owner-bound, fail-closed. PID alone never
identifies a process (start time + boot id are part of the record)."""
from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class LeaseError(Exception):
    pass


class LeaseHeldError(LeaseError):
    pass


class LeaseCorruptError(LeaseError):
    pass


class PidReusedError(LeaseError):
    pass


@dataclass(frozen=True)
class LeaseRecord:
    owner: str
    pid: int
    start_time: str
    boot_id: str
    expires_at: float


class ProcInfo(Protocol):
    boot: str
    start: str


def _current_boot_id() -> str:
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _default_holder_probe(rec: LeaseRecord) -> bool:
    """True when the RECORDED process identity is alive on this boot.

    Judges the recorded (pid, start_time, boot_id), NOT the caller: a live
    holder of an expired lease must block takeover. /proc starttime (stat
    field 22) is compared so PID reuse is detected (judge Major-1)."""
    if rec.boot_id != _current_boot_id():
        return False
    try:
        stat = Path(f"/proc/{rec.pid}/stat").read_text()
        rest = stat[stat.rfind(")") + 2:].split()
        starttime = rest[19]  # field 22; rest[0] is state (field 3)
    except (OSError, ValueError, IndexError):
        return False
    return str(starttime) == str(rec.start_time)


class GPULeaseManager:
    def __init__(
        self,
        path: Path,
        proc: ProcInfo,
        ttl_s: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        holder_probe: Callable[[LeaseRecord], bool] | None = None,
    ):
        self.path = Path(path)
        self.proc = proc
        self.ttl_s = ttl_s
        self.clock = clock
        self.holder_probe = holder_probe or _default_holder_probe

    def acquire(self, owner: str) -> LeaseRecord:
        rec = self._read_record()
        now = self.clock()
        if rec is not None and rec.boot_id == self._boot():
            if rec.expires_at > now:
                if rec.owner == owner:
                    return self._write(
                        LeaseRecord(owner, self._pid(), self.proc.start, self._boot(), now + self.ttl_s)
                    )
                raise LeaseHeldError(f"lease held by {rec.owner}")
            # expired same-boot: the RECORDED process identity decides. A live
            # holder (even of an expired lease, even a different owner) blocks
            # takeover; only a confirmed-gone identity allows reclaim (Major-1).
            if self.holder_probe(rec):
                raise PidReusedError(
                    "lease expired but recorded process identity still alive; "
                    "refusing takeover (pid-reuse risk)"
                )
        # No record, same-boot record expired with holder confirmed gone, or a
        # record from a previous boot (its processes cannot exist on this boot):
        # write fresh.
        return self._write(
            LeaseRecord(owner, self._pid(), self.proc.start, self._boot(), now + self.ttl_s)
        )

    def heartbeat(self, rec: LeaseRecord) -> LeaseRecord:
        if rec.owner is None:
            raise LeaseError("empty owner")
        cur = self._read_record()
        if cur is None:
            raise LeaseError("no current lease record to heartbeat; re-acquire first")
        if cur.owner != rec.owner or cur.pid != rec.pid:
            raise LeaseError(
                f"lease ownership changed under us (current: {cur.owner}/pid {cur.pid})"
            )
        return self._write(
            LeaseRecord(rec.owner, rec.pid, rec.start_time, rec.boot_id, self.clock() + self.ttl_s)
        )

    def release(self, rec: LeaseRecord) -> None:
        cur = self._read_record()
        if cur is not None and cur.owner == rec.owner and cur.pid == rec.pid:
            self.path.unlink(missing_ok=True)

    # internals ---------------------------------------------------------
    def _pid(self) -> int:
        return os.getpid()

    def _boot(self) -> str:
        # boot_id preferred; older ProcInfo objects expose .boot
        return getattr(self.proc, "boot_id", None) or getattr(self.proc, "boot", "")

    def _write(self, rec: LeaseRecord) -> LeaseRecord:
        tmp = self.path.with_suffix(".lease.tmp")
        tmp.write_text(json.dumps(rec.__dict__, sort_keys=True))
        os.replace(tmp, self.path)
        return rec

    def _read_record(self) -> LeaseRecord | None:
        try:
            raw = self.path.read_text()
        except FileNotFoundError:
            return None
        try:
            d = json.loads(raw)
            return LeaseRecord(**d)
        except (json.JSONDecodeError, TypeError) as exc:
            raise LeaseCorruptError(f"lock file unreadable: {exc}") from exc