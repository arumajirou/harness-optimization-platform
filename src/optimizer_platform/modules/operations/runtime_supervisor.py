"""Runtime Supervisor: the single authority for model lifecycle operations.

Composes the registry (Task 1), the persistent lease manager (Task 2, optional
here), the lifecycle state store (Task 3) and WorkerControl (systemd in
production, fakes in tests). Routers are never lifecycle actors: only this
supervisor starts/stops/switches model worker units (ADR-RH-003).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import asdict
from typing import Protocol

from .model_registry import ModelEntry, ModelRegistry
from .model_residency import CircuitOpen, ResidencyController, _monotonic
from .runtime_ownership import ProcessObservation, verify_ownership
from .runtime_state import (
    IN_PROGRESS_STATES,
    LifecycleState,
    RuntimeState,
    RuntimeStateStore,
    WorkerIdentity,
)
from .runtime_verification import LeaseGpuReleaseVerifier, WorkerControlProcessVerifier


class SupervisorError(ValueError):
    pass


def worker_unit(model: str) -> str:
    return f"model-worker@{model}.service"


class WorkerControl(Protocol):
    def start(self, unit: str) -> None: ...
    def stop(self, unit: str) -> None: ...
    def is_active(self, unit: str) -> bool: ...


class RuntimeSupervisor:
    def __init__(
        self,
        *,
        registry: ModelRegistry,
        lease,
        state_store: RuntimeStateStore,
        workers: WorkerControl,
        clock=_monotonic,
        drain_timeout_seconds: float = 30.0,
        controller: ResidencyController | None = None,
        health=None,
        base_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 300.0,
        max_restarts: int = 5,
        process_verifier=None,
        gpu_release_verifier=None,
        proc_table=None,
        endpoint_probe=None,
        descendants_probe=None,
    ) -> None:
        self._registry = registry
        self._lease = lease
        self._states = state_store
        self._workers = workers
        self._clock = clock
        self._drain_timeout = drain_timeout_seconds
        self._health = health
        self._base_backoff = base_backoff_seconds
        self._max_backoff = max_backoff_seconds
        self._max_restarts = max_restarts
        # J-03: explicit stop-verification ports (injectable; defaults observe
        # the WorkerControl unit state and the lease store, fail closed).
        self._process_verifier = process_verifier or WorkerControlProcessVerifier(
            workers,
            proc_table=proc_table,
            endpoint_probe=endpoint_probe,
            descendants_probe=descendants_probe,
        )
        self._gpu_release_verifier = gpu_release_verifier or LeaseGpuReleaseVerifier(lease)
        self._lock = threading.RLock()
        self.controller = controller or ResidencyController(
            budget_mib=16384,
            ttl_seconds=60.0,
            queue_maxsize=8,
            clock=clock,
        )
        # approvals live on the controller; the supervisor consumes them
        self.transitions = self.controller.transitions

    # -- helpers --

    def _require_model(self, name: str) -> ModelEntry:
        entry = self._registry.get(name)
        if entry is None:
            raise SupervisorError(f"model {name} is not registered")
        return entry

    def _mark_failed(self, error: str) -> None:
        with self._lock:
            state = self._states.load()
            state.last_error = error
            if state.phase in (
                LifecycleState.STOPPED,
                LifecycleState.FAILED,
                LifecycleState.QUARANTINED,
            ):
                self._states.save(state)
            else:
                try:
                    self._states.transition(state, LifecycleState.FAILED)
                except Exception:  # noqa: BLE001 - any transition failure must still persist the forensic state
                    self._states.save(state)

    # -- lifecycle API (the only authorized entry points) --

    def ensure_model(self, name: str) -> str:
        """Idempotent start: duplicate/concurrent requests never double-start."""
        name = self._registry.resolve_alias(name)
        entry = self._require_model(name)
        # J-06: wire the registry identity fingerprint into the request-path
        # controller's fail-closed alias mechanism (register fingerprint first,
        # then aliases; both are idempotent).
        self.controller.register_model_fingerprint(name, entry.effective_fingerprint())
        for alias in self._registry.aliases_for(name):
            self.controller.register_alias(alias, name)
        unit = worker_unit(name)
        with self._lock:
            state = self._states.load()
            if (
                state.resident_model == name
                and state.phase in (LifecycleState.READY, LifecycleState.BUSY)
                and self._workers.is_active(unit)
            ):
                return name
            if state.phase in IN_PROGRESS_STATES:
                if state.resident_model in (None, name):
                    return name  # duplicate load request: already in progress
                raise SupervisorError(
                    f"model {state.resident_model} is starting; cannot load {name} concurrently"
                )
            if state.resident_model not in (None, name):
                raise SupervisorError(
                    f"model {state.resident_model} is resident; use switch_model to change"
                )
            if state.phase is not LifecycleState.STOPPED:
                # fail-closed: FAILED/QUARANTINED require verified recovery first
                raise SupervisorError(
                    f"state {state.phase.value} requires runtime recover before ensure"
                )
            state = self._states.transition(state, LifecycleState.LEASE_PENDING)
            state.resident_model = name
            self._states.save(state)
        lease = None
        try:
            if self._lease is not None:
                entry = self._require_model(name)
                lease = self._lease.acquire(
                    name, entry.vram_mib, owner="supervisor", wait_seconds=self._drain_timeout
                )
            with self._lock:
                state = self._states.load()
                if lease is not None:
                    state.lease_token = lease.token
                    state.lease_epoch = lease.epoch
                self._states.save(state)
                self._states.transition(state, LifecycleState.STARTING)
                self._workers.start(unit)
                self._states.transition(state, LifecycleState.LOADING)
                self._states.transition(state, LifecycleState.WARMING)
                # RT07 gate (spec test 9): READY requires readiness + inference
                # probe pass; HTTP200/PID alone never reaches READY.
                if self._health is not None and not self._health.wait_ready(name):
                    self._states.transition(state, LifecycleState.FAILED)
                    raise SupervisorError(
                        f"model {name} not READY: readiness/inference probe failed"
                    )
                self._states.transition(state, LifecycleState.READY)
                # J-05: a verified READY load closes the retry circuit.
                self.controller.breaker.record_success()
        except Exception as exc:
            if lease is not None:
                try:
                    self._lease.release(lease.token, owner="supervisor")
                except Exception:  # noqa: BLE001,S110 - best-effort cleanup; original error re-raised; recover() sweeps stale leases
                    pass
            # J-05: lifecycle failures feed the existing CircuitBreaker.
            self.controller.breaker.record_failure()
            self._mark_failed(str(exc))
            raise
        return name

    def stop_model(self, name: str) -> str:
        """Idempotent graceful stop: drain, stop, then verify release."""
        with self._lock:
            state = self._states.load()
            if state.resident_model != name:
                if state.phase == LifecycleState.STOPPED:
                    return name  # idempotent no-op
                raise SupervisorError(
                    f"model {state.resident_model} is resident; cannot stop {name}"
                )
            if state.phase == LifecycleState.BUSY:
                state = self._states.transition(state, LifecycleState.READY)
            self.controller.drain(self._drain_timeout)
            state = self._states.transition(state, LifecycleState.DRAINING)
            unit = worker_unit(name)
            self._workers.stop(unit)
            state = self._states.transition(state, LifecycleState.STOPPING)
            state = self._states.transition(state, LifecycleState.VERIFYING_RELEASE)
            # J-03: STOPPED only on PASS of process + GPU release verification;
            # a surviving process enters FAILED with evidence and keeps its lease.
            if not self._verify_process_release(state, name, unit):
                return name
            if not self._verify_gpu_release(state, name):
                return name
            state = self._states.transition(state, LifecycleState.STOPPED)
            state.resident_model = None
            self._states.save(state)
        return name

    def switch_model(self, to: str, *, request_id: str | None = None) -> str:
        """One-time-approval-bound model switch; old worker drained and stopped."""
        self._require_model(to)
        with self._lock:
            state = self._states.load()
            frm = state.resident_model
            if frm is None:
                raise SupervisorError("no resident model to switch from")
            if frm == to:
                return to  # idempotent
            self.transitions.consume(request_id, frm, to)
            old_unit = worker_unit(frm)
            if state.phase == LifecycleState.BUSY:
                state = self._states.transition(state, LifecycleState.READY)
            self.controller.drain(self._drain_timeout)
            state = self._states.transition(state, LifecycleState.DRAINING)
            self._workers.stop(old_unit)
            state = self._states.transition(state, LifecycleState.STOPPING)
            state = self._states.transition(state, LifecycleState.VERIFYING_RELEASE)
            # J-03: the switch shares the verified stop path — an unverified old
            # worker blocks the switch (FAILED, new model never started).
            if not self._verify_process_release(state, frm, old_unit):
                raise SupervisorError(state.last_error or f"stop verification failed for {frm}")
            if not self._verify_gpu_release(state, frm):
                raise SupervisorError(state.last_error or f"GPU release verification failed for {frm}")
            state = self._states.transition(state, LifecycleState.STOPPED)
            state.resident_model = None
            self._states.save(state)
        return self.ensure_model(to)

    def _verify_process_release(self, state: RuntimeState, model: str, unit: str) -> bool:
        """Gate VERIFYING_RELEASE -> STOPPED on the process port; on failure
        preserve forensic evidence in last_error and keep the GPU lease."""
        recorded = getattr(state, "worker_identity", None)
        identity = WorkerIdentity(**recorded) if recorded is not None else None
        result = self._process_verifier.verify_worker_stopped(
            unit=unit, model=model, identity=identity
        )
        if result.passed:
            return True
        state.last_error = result.evidence
        self._states.transition(state, LifecycleState.FAILED)
        self._states.save(state)
        return False

    def _verify_gpu_release(self, state: RuntimeState, model: str) -> bool:
        """Release the (verified-dead) worker's lease, then confirm GPU
        ownership reconciliation through the GPU release port."""
        token = state.lease_token
        self._release_lease(state)
        result = self._gpu_release_verifier.verify_release(
            model=model, lease_token=token, lease_epoch=state.lease_epoch
        )
        if result.passed:
            return True
        state.last_error = result.evidence
        self._states.transition(state, LifecycleState.FAILED)
        self._states.save(state)
        return False

    # -- request path (guarded dispatch delegated to the residency core) --

    def dispatch(
        self,
        *,
        request_id: str,
        session_id: str,
        workload: str,
        model: str,
        execute: Callable,
        token=None,
        vram_mib: int = 0,
        lease_wait_seconds: float | None = None,
    ):
        model = self._registry.resolve_alias(model)
        self._require_model(model)
        took_busy = False
        with self._lock:
            state = self._states.load()
            if state.phase == LifecycleState.READY:
                self._states.transition(state, LifecycleState.BUSY)
                took_busy = True
        try:
            return self.controller.dispatch(
                request_id=request_id,
                session_id=session_id,
                workload=workload,
                model=model,
                execute=execute,
                token=token,
                vram_mib=vram_mib,
                lease_wait_seconds=lease_wait_seconds,
            )
        finally:
            if took_busy:
                with self._lock:
                    state = self._states.load()
                    if state.phase == LifecycleState.BUSY:
                        self._states.transition(state, LifecycleState.READY)

    def status(self) -> dict:
        with self._lock:
            state = self._states.load()
            return {
                "resident_model": state.resident_model,
                "phase": state.phase.value,
                "lease_token": state.lease_token,
                "restart_counts": dict(state.restart_counts),
                "last_error": state.last_error,
                "command_ledger": dict(state.command_ledger),
            }

    @property
    def lease(self):
        """The GPU lease manager under this supervisor (may be None)."""
        return self._lease

    def inventory(self) -> dict:
        """Worker inventory for router re-registration (no lifecycle issued)."""
        with self._lock:
            state = self._states.load()
            if state.resident_model is None:
                return {}
            return {state.resident_model: {"phase": state.phase.value}}

    def _release_lease(self, state: RuntimeState) -> None:
        if self._lease is not None and state.lease_token is not None:
            try:
                self._lease.release(state.lease_token, owner="supervisor")
            except Exception:  # noqa: BLE001,S110 - stale leases swept by recover(); never block stop
                pass
            state.lease_token = None
            # lease_epoch (generation) is monotonic: never reset on release

    def execute_command(self, cmd, operation: str, **params) -> dict:
        """Idempotent, generation-fenced lifecycle command (spec tests 4/6/14)."""
        with self._lock:
            state = self._states.load()
            entry = state.command_ledger.get(cmd.idempotency_key)
            if entry is not None:
                return entry["result"]
            current_gen = state.lease_epoch
            if cmd.expected_generation != current_gen:
                raise SupervisorError(
                    f"stale generation: command expects {cmd.expected_generation}, current {current_gen}"
                )
        if operation == "ensure":
            result = {"model": self.ensure_model(params["name"])}
        elif operation == "stop":
            result = {"model": self.stop_model(params["name"])}
        elif operation == "switch":
            result = {"model": self.switch_model(params["to"], request_id=params.get("request_id"))}
        else:
            raise SupervisorError(f"unknown operation {operation}")
        with self._lock:
            state = self._states.load()
            state.command_ledger[cmd.idempotency_key] = {
                "command_id": cmd.command_id,
                "actor": cmd.actor,
                "reason": cmd.reason,
                "result": result,
            }
            self._states.save(state)
        return result

    # -- recovery, backoff, reconciliation (Task 5) --

    def _to_stopped(self, state: RuntimeState) -> RuntimeState:
        """Normalize an observed phase to STOPPED via spec paths only."""
        while state.phase is not LifecycleState.STOPPED:
            phase = state.phase
            if phase in (LifecycleState.FAILED, LifecycleState.QUARANTINED, LifecycleState.RECOVERING):
                if phase is LifecycleState.RECOVERING:
                    state = self._states.transition(state, LifecycleState.STOPPED)
                else:
                    state = self._states.transition(state, LifecycleState.RECOVERING)
                continue
            if phase in IN_PROGRESS_STATES or phase is LifecycleState.LEASE_PENDING:
                state = self._states.transition(state, LifecycleState.FAILED)
                continue
            if phase in (LifecycleState.READY, LifecycleState.BUSY):
                state = self._states.transition(state, LifecycleState.DRAINING)
                continue
            nxt = {
                LifecycleState.DRAINING: LifecycleState.STOPPING,
                LifecycleState.STOPPING: LifecycleState.VERIFYING_RELEASE,
                LifecycleState.VERIFYING_RELEASE: LifecycleState.STOPPED,
            }[phase]
            state = self._states.transition(state, nxt)
        return state

    def recover(self, proc_table=None) -> dict:
        """Crash recovery: sweep stale leases, reclaim orphan workers, quarantine
        unknown ownership (spec tests 15/17). ``proc_table(unit)`` returns a
        ProcessObservation-like dict or None when ownership is unknown.

        J-02: an observed worker is only adopted when its identity verifies
        against the recorded WorkerIdentity (PID, start ticks, boot id, cgroup,
        model fingerprint) and its lease generation is current; every rejection
        fails closed into QUARANTINED — never directly into READY."""
        now = self._clock()
        reclaimed = self._lease.takeover_stale(now) if self._lease is not None else []
        with self._lock:
            state = self._states.load()
            restored = state.resident_model is not None or state.phase is not LifecycleState.STOPPED
            orphans: list[str] = []
            quarantined: list[str] = []
            worker_crashed = False
            lease_stale = state.lease_token is not None and (
                self._lease is None or state.lease_token not in self._lease.active()
            )
            if lease_stale:
                state.lease_token = None
                # lease_epoch (generation) is monotonic: never reset here
                self._states.save(state)
            if state.resident_model is not None and state.phase is not LifecycleState.STOPPED:
                unit = worker_unit(state.resident_model)
                if not self._workers.is_active(unit):
                    orphans.append(unit)
                    worker_crashed = True
                    self._workers.stop(unit)  # idempotent re-assert of ownership
                    state = self._to_stopped(state)
                    state.resident_model = None
                    state.last_error = state.last_error or f"orphan worker reclaimed: {unit}"
                    self._states.save(state)
                elif proc_table is not None and state.phase in (
                    LifecycleState.READY,
                    LifecycleState.BUSY,
                ):
                    rejection = self._identity_rejection(state, unit, proc_table(unit), lease_stale)
                    if rejection is not None:
                        state = self._states.transition(state, LifecycleState.FAILED)
                        state = self._states.transition(state, LifecycleState.QUARANTINED)
                        quarantined.append(unit)
                        state.last_error = rejection
                        self._states.save(state)
                        # J-05: recovery quarantine is a failure event; repeated
                        # recover() on an already-quarantined unit is suppressed
                        # (phase gate above), so the breaker is consumed once.
                        self.controller.breaker.record_failure()
            return {
                "recovered_leases": len(reclaimed),
                "orphan_units": orphans,
                "state_restored": restored,
                "worker_crashed": worker_crashed,
                "quarantined": quarantined,
            }

    def record_worker_identity(self, model: str, identity: WorkerIdentity) -> None:
        """Record the desired WorkerIdentity (J-02): recovery adopts an observed
        worker only when its observation verifies against this record."""
        with self._lock:
            state = self._states.load()
            if state.resident_model != model:
                raise SupervisorError(f"cannot record identity: model {model} is not resident")
            state.worker_identity = asdict(identity)
            self._states.save(state)

    @staticmethod
    def _identity_rejection(
        state: RuntimeState, unit: str, observation, lease_stale: bool
    ) -> str | None:
        """Fail-closed rejection reason for an observed worker, or None to adopt.

        Rejects: unknown ownership, invalid PID, invalid process start time,
        stale lease generation, unrecorded/mismatched identity (pid reuse,
        boot id, cgroup) and model fingerprint mismatch."""
        if observation is None:
            return f"unknown ownership for {unit}"
        pid = observation.get("pid")
        ticks = observation.get("start_ticks")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return f"invalid pid observation for {unit}: {pid!r}"
        if isinstance(ticks, bool) or not isinstance(ticks, int) or ticks < 0:
            return f"invalid process start time for {unit}: {ticks!r}"
        if lease_stale:
            return f"stale lease generation for {unit}"
        recorded = state.worker_identity
        if recorded is None:
            return f"unverified worker identity for {unit}: no recorded identity"
        try:
            identity = WorkerIdentity(**recorded)
        except (TypeError, ValueError):
            return f"invalid recorded identity for {unit}"
        try:
            observed = ProcessObservation(
                pid=pid,
                start_ticks=ticks,
                boot_id=str(observation.get("boot_id") or ""),
                cgroup=str(observation.get("cgroup") or ""),
                cmd_fingerprint=str(observation.get("cmd_fingerprint") or ""),
            )
        except (TypeError, ValueError):
            return f"invalid observation shape for {unit}"
        result = verify_ownership(identity, observed)
        if not result.matched:
            return f"ownership {result.reason} for {unit}"
        if observed.cmd_fingerprint and identity.config_hash and (
            observed.cmd_fingerprint != identity.config_hash
        ):
            return f"model fingerprint mismatch for {unit}"
        return None

    def record_restart(self, model: str) -> None:
        with self._lock:
            state = self._states.load()
            state.restart_counts[model] = state.restart_counts.get(model, 0) + 1
            self._states.save(state)
            # J-05: the restart ledger feeds the same CircuitBreaker as the
            # lifecycle path (unified retry accounting, no second breaker).
            self.controller.breaker.record_failure()

    def backoff(self, model: str) -> float:
        """Exponential restart backoff, capped; bounded by max_restarts (no infinite loop).
        J-05: also suppressed while the circuit breaker is open (bounded retry)."""
        with self._lock:
            state = self._states.load()
            count = state.restart_counts.get(model, 0)
            if count >= self._max_restarts:
                state.last_error = f"{model}: restart budget exhausted (gave_up)"
                self._states.save(state)
                raise SupervisorError(state.last_error)
            try:
                self.controller.breaker.guard()
            except CircuitOpen as exc:
                raise SupervisorError(f"{model}: restart suppressed while circuit open: {exc}") from exc
            return min(self._base_backoff * (2**count), self._max_backoff)

    def reconcile_vram(self, sampled_mib: int) -> bool:
        """GPU memory reconciliation against the registry reservation."""
        with self._lock:
            state = self._states.load()
            if state.resident_model is None:
                return True
            entry = self._registry.get(state.resident_model)
            if entry is None:
                return False
            return sampled_mib <= entry.vram_mib
