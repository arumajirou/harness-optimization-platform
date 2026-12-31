"""Stop-verification ports (J-03 repair): STOPPED never without verified release.

Issue #60 spec test 10 requires process-tree + GPU release verification before
a successful stop. The supervisor gates ``VERIFYING_RELEASE -> STOPPED`` on
these ports passing. Default implementations fail closed on observable
mismatch; checks that are not observable in the current environment are
recorded as ``None`` (never silently assumed). Domain is stdlib-only; the
process table, endpoint probe and descendant probe are injected callables.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .runtime_state import WorkerIdentity


@dataclass(frozen=True)
class VerificationResult:
    """pass/fail plus per-check evidence; ``None`` check = not observable."""

    passed: bool
    checks: dict
    evidence: str


class ProcessVerificationPort(Protocol):
    """Verifies the worker process tree is really gone before STOPPED."""

    def verify_worker_stopped(
        self, *, unit: str, model: str, identity: WorkerIdentity | None = None
    ) -> VerificationResult: ...


class GpuReleaseVerificationPort(Protocol):
    """Verifies GPU ownership reconciliation and lease release before STOPPED."""

    def verify_release(
        self, *, model: str, lease_token: int | None = None, lease_epoch: int | None = None
    ) -> VerificationResult: ...


def _failed(checks: dict, evidence: str) -> VerificationResult:
    return VerificationResult(passed=False, checks=checks, evidence=evidence)


class WorkerControlProcessVerifier:
    """Default process port: unit liveness via WorkerControl (single stop
    request per lifecycle call — never repeated kills of unrelated processes);
    PID identity / start time / boot id / cgroup ownership verified against the
    recorded WorkerIdentity when an observation table is injected; descendant
    termination and worker endpoint closure verified when probes are injected.
    """

    def __init__(self, workers, *, proc_table=None, endpoint_probe=None, descendants_probe=None):
        self._workers = workers
        self._proc_table = proc_table
        self._endpoint_probe = endpoint_probe
        self._descendants_probe = descendants_probe

    def verify_worker_stopped(self, *, unit: str, model: str, identity=None) -> VerificationResult:
        checks: dict = {}
        checks["unit_inactive"] = not self._workers.is_active(unit)
        if identity is not None:
            observation = self._proc_table(unit) if self._proc_table is not None else None
            if observation is None:
                # recorded identity but no observation: fail closed (unknown)
                checks["pid_identity"] = False
                checks["start_time"] = False
                checks["boot_id"] = False
                checks["cgroup"] = False
            else:
                checks["pid_identity"] = observation.get("pid") == identity.pid
                checks["start_time"] = observation.get("start_ticks") == identity.process_start_ticks
                checks["boot_id"] = observation.get("boot_id") == identity.boot_id
                checks["cgroup"] = observation.get("cgroup") == identity.cgroup
        else:
            for name in ("pid_identity", "start_time", "boot_id", "cgroup"):
                checks[name] = None
        checks["descendants_terminated"] = (
            len(self._descendants_probe(unit)) == 0 if self._descendants_probe is not None else None
        )
        checks["endpoint_closed"] = (
            not self._endpoint_probe(unit) if self._endpoint_probe is not None else None
        )
        failed = [name for name, ok in checks.items() if ok is False]
        if failed:
            evidence = (
                f"stop verification FAILED for {unit} ({model}): "
                + ", ".join(f"{name}=False" for name in failed)
            )
            return _failed(checks, evidence)
        return VerificationResult(passed=True, checks=checks, evidence=f"{unit} release verified")


class LeaseGpuReleaseVerifier:
    """Default GPU port: ownership reconciliation + lease release observed
    through the lease manager (store is the fencing authority)."""

    def __init__(self, lease) -> None:
        self._lease = lease

    def verify_release(
        self, *, model: str, lease_token: int | None = None, lease_epoch: int | None = None
    ) -> VerificationResult:
        if self._lease is None:
            return VerificationResult(
                passed=True,
                checks={"ownership_reconciled": None, "lease_released": None},
                evidence="no lease subsystem configured; GPU release not observable",
            )
        active = self._lease.active()
        checks = {
            "lease_released": lease_token is None or lease_token not in active,
            "ownership_reconciled": not any(rec.model == model for rec in active.values()),
        }
        failed = [name for name, ok in checks.items() if ok is False]
        if failed:
            return _failed(
                checks,
                f"GPU release verification FAILED for {model}: " + ", ".join(failed),
            )
        return VerificationResult(passed=True, checks=checks, evidence=f"{model} GPU release verified")