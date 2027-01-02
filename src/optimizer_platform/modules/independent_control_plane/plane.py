"""Independent CPU Control Plane (Campaign v5 §2/§3).

Runs independently of the GPU runtime: process discovery, identity
validation (PID-reuse protection), health monitoring, lease observation,
manifest validation, maintenance-window detection with bounded wait,
transition orchestration (timeout/retry budget/cancellation/rollback),
audit logging (hash-chained), checkpoint persistence and an independent
watchdog.

GPU-independence: the core is pure logic with injected callables
(process table, lock reader, health probe, sleeper). No nvidia-smi, no
GPU requirement, no production connection — production adapters live
behind a separate safety gate.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "AuditLog",
    "Checkpoint",
    "FakeProcessTable",
    "HealthMonitor",
    "LeaseObservation",
    "LeaseObserver",
    "ManifestValidator",
    "ProcessIdentity",
    "RecoveryPlan",
    "RecoveryPlanner",
    "RuntimeProber",
    "TransitionOrchestrator",
    "Watchdog",
    "WindowConfig",
    "WindowDetector",
]

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    start_ticks: int  # /proc/<pid> start time — PID-reuse protection field
    comm: str


class FakeProcessTable:
    """Injectable process table for CPU-only tests (no /proc, no GPU)."""

    def __init__(self, procs: list[ProcessIdentity] | None = None) -> None:
        self._procs: list[ProcessIdentity] = list(procs or [])

    def scan(self) -> list[ProcessIdentity]:
        return list(self._procs)

    def add(self, proc: ProcessIdentity) -> None:
        self._procs.append(proc)

    def remove(self, pid: int) -> None:
        self._procs = [p for p in self._procs if p.pid != pid]


class RuntimeProber:
    def __init__(self, table: FakeProcessTable, clock: Callable[[], int]) -> None:
        self._table = table
        self._clock = clock

    def discover(self, comm: str) -> list[ProcessIdentity]:
        return [p for p in self._table.scan() if p.comm == comm]

    @staticmethod
    def validate_identity(current: ProcessIdentity, recorded_start_ticks: int) -> bool:
        """True only when the live process still has the recorded start time."""
        return current.start_ticks == recorded_start_ticks


class HealthMonitor:
    def __init__(self, probe: Callable[[str], bool], clock: Callable[[], int]) -> None:
        self._probe = probe
        self._clock = clock

    def check(self, service: str) -> bool:
        return bool(self._probe(service))


@dataclass(frozen=True)
class LeaseObservation:
    lease_name: str
    holder_pid: int | None
    stale: bool
    resource: str = ""


class LeaseObserver:
    def __init__(
        self,
        table: FakeProcessTable,
        read_lock: Callable[[str], dict | None],
    ) -> None:
        self._table = table
        self._read_lock = read_lock

    def observe(self, lease_name: str) -> LeaseObservation:
        data = self._read_lock(lease_name)
        if not data:
            return LeaseObservation(lease_name, None, True, "")
        pid = int(data.get("pid", 0))
        ticks = int(data.get("start_ticks", -1))
        live = any(p.pid == pid and p.start_ticks == ticks for p in self._table.scan())
        return LeaseObservation(
            lease_name, pid, not live, str(data.get("resource", ""))
        )


class ManifestValidator:
    REQUIRED_KEYS = ("version", "steps", "rollback")

    def __init__(self, clock: Callable[[], int]) -> None:
        self._clock = clock

    @staticmethod
    def validate_sha(path: str, expected_sha: str) -> bool:
        digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        return digest == expected_sha

    @staticmethod
    def validate_schema(manifest: dict) -> bool:
        return all(key in manifest for key in ManifestValidator.REQUIRED_KEYS)


_WINDOW_CONDITIONS = (
    "no_active_gpu_session",
    "no_pending_requests",
    "router_queue_empty",
    "basalt_state_safe",
    "lease_normal",
    "rollback_assets_present",
    "control_plane_running",
    "vram_capacity_confirmed",
    "cpu_recovery_path_available",
)


@dataclass(frozen=True)
class WindowConfig:
    max_wait_s: int

    @staticmethod
    def condition_names() -> tuple[str, ...]:
        return _WINDOW_CONDITIONS


class WindowDetector:
    """Maintenance window = ALL conditions true; otherwise postpone.

    Waits are bounded by the configured budget — never infinite (§3).
    """

    def __init__(self, conditions: dict[str, bool], config: WindowConfig) -> None:
        self._conditions = conditions
        self._config = config

    def window_open(self) -> bool:
        return all(self._conditions.get(name, False) for name in _WINDOW_CONDITIONS)

    def postpone_reasons(self) -> list[str]:
        return [
            name for name in _WINDOW_CONDITIONS if not self._conditions.get(name, False)
        ]

    def wait_until_open(self, clock_tick: Callable[[int], None], budget_s: int) -> str:
        if self.window_open():
            return "opened"
        for elapsed in range(1, budget_s + 1):
            clock_tick(elapsed)
            if self.window_open():
                return "opened"
            if elapsed >= self._config.max_wait_s:
                return "budget_exceeded"
        return "budget_exceeded"


class AuditLog:
    def __init__(self, clock: Callable[[], int]) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        self._entries: list[dict[str, object]] = []

    def record(self, action: str, detail: str = "") -> None:
        with self._lock:
            prev = self._entries[-1]["hash"] if self._entries else GENESIS_HASH
            ts = self._clock()
            payload = f"{prev}|{ts}|{action}|{detail}"
            entry: dict[str, object] = {
                "ts": ts,
                "action": action,
                "detail": detail,
                "prev_hash": prev,
                "hash": hashlib.sha256(payload.encode()).hexdigest(),
            }
            self._entries.append(entry)

    def records(self) -> list[dict[str, object]]:
        with self._lock:
            return list(self._entries)

    def verify_chain(self) -> bool:
        with self._lock:
            prev = GENESIS_HASH
            for entry in self._entries:
                payload = f"{prev}|{entry['ts']}|{entry['action']}|{entry['detail']}"
                if (
                    entry["prev_hash"] != prev
                    or entry["hash"] != hashlib.sha256(payload.encode()).hexdigest()
                ):
                    return False
                prev = str(entry["hash"])
            return True


class TransitionOrchestrator:
    """Bounded orchestration: timeout, retry budget, cancellation, rollback."""

    def __init__(self, clock: Callable[[], int], audit: AuditLog) -> None:
        self._clock = clock
        self._audit = audit
        self._cancelled: set[int] = set()

    def cancel_token(self) -> int:
        token = self._clock()
        self._cancelled.discard(token)
        return token

    def cancel(self, token: int) -> None:
        self._cancelled.add(token)

    def _is_cancelled(self, token: int | None) -> bool:
        return token is not None and token in self._cancelled

    def run(
        self,
        name: str,
        steps: list[Callable[[], None]],
        rollbacks: list[Callable[[], None]],
        timeout_s: int,
        retry_budget: int,
        sleeper: Callable[[float], None],
        cancel_token: int | None = None,
    ) -> bool:
        self._audit.record("TRANSITION_START", name)
        for index, step in enumerate(steps):
            if self._is_cancelled(cancel_token):
                self._rollback(name, rollbacks)
                self._audit.record("TRANSITION_CANCELLED", name)
                return False
            attempt = 0
            succeeded = False
            while attempt <= retry_budget:
                try:
                    step()
                    succeeded = True
                    break
                except TimeoutError:
                    self._audit.record(
                        "STEP_TIMEOUT",
                        f"{name}[{index}] attempt={attempt} timeout_s={timeout_s}",
                    )
                    self._rollback(name, rollbacks)
                    return False
                except (
                    OSError,
                    RuntimeError,
                    ValueError,
                ) as exc:  # bounded retry on transient failure
                    attempt += 1
                    self._audit.record(
                        "STEP_RETRY",
                        f"{name}[{index}] attempt={attempt} err={type(exc).__name__}",
                    )
                    if attempt > retry_budget:
                        break
                    sleeper(0.1 * attempt)
            if not succeeded:
                self._rollback(name, rollbacks)
                self._audit.record("TRANSITION_FAILED", f"{name} at step {index}")
                return False
        self._audit.record("TRANSITION_OK", name)
        return True

    def _rollback(self, name: str, rollbacks: list[Callable[[], None]]) -> None:
        for step in reversed(rollbacks):
            step()
        self._audit.record("ROLLBACK_DONE", name)


@dataclass(frozen=True)
class RecoveryPlan:
    restorable: bool
    revalidates_readiness: bool
    escalate_reason: str = ""


class RecoveryPlanner:
    """Recovery only after revalidating old-model readiness + lease (§9)."""

    def __init__(
        self, gate, clock: Callable[[], int]
    ) -> None:  # ReadinessGate (duck-typed)
        self._gate = gate
        self._clock = clock

    def plan_recovery(
        self,
        lost_model_id: str,
        previous_pin: str,
        previous_generation: int,
        lease_holder: str,
    ) -> RecoveryPlan:
        latest = self._gate._latest(previous_pin)
        if latest is not None and latest.lease_holder != lease_holder:
            return RecoveryPlan(
                False,
                True,
                f"lease holder mismatch for {previous_pin}: recorded={latest.lease_holder} requested={lease_holder}",
            )
        if self._gate.is_ready(previous_pin, previous_generation, lease_holder):
            return RecoveryPlan(
                True, True, f"{previous_pin} revalidated after {lost_model_id} loss"
            )
        return RecoveryPlan(
            False,
            True,
            f"old model {previous_pin} not ready after {lost_model_id} loss",
        )


class Checkpoint:
    """JSON state persistence; survives control-plane restarts."""

    VERSION = 1

    def __init__(self, path: Path, clock: Callable[[], int]) -> None:
        self._path = Path(path)
        self._clock = clock

    def save(self, state: dict) -> None:
        payload = {
            "checkpoint_version": self.VERSION,
            "ts": self._clock(),
            "state": state,
        }
        tmp = self._path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload))
        tmp.replace(self._path)

    def load(self) -> dict:
        return json.loads(self._path.read_text())


class Watchdog:
    """Independent staleness detector for the supervisor itself (§2.2-15)."""

    def __init__(self, clock: Callable[[], int], heartbeat_budget_s: int) -> None:
        self._clock = clock
        self._budget = heartbeat_budget_s
        self._last_beat: int | None = None

    def beat(self) -> None:
        self._last_beat = self._clock()

    def tick(self, elapsed_s: int) -> str:
        if self._last_beat is None:
            return "stale"
        return "ok" if elapsed_s <= self._budget else "stale"
