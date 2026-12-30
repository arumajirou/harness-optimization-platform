"""Planned stop and exact restoration of the router-managed model service.

Standard library only (frozen into every campaign for the watchdog). Rules:

* the service is rediscovered at stop time; a start-of-campaign snapshot is
  only the statement of which model must come back, never where it still runs
* every refusal and every failure carries a code and a detail
* a model another client loaded is never evicted, by stop or by restoration
* restoration means: same model and context, a process owned by the router,
  holding both leases and the GPU, answering, and stable across confirmations
"""

from __future__ import annotations

import signal
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

from optimizer_platform.integrations.benchmarks.host_probe import (
    ProbeError,
    ProcessIdentity,
)


@dataclass(frozen=True)
class Failure:
    code: str
    detail: str

    def __str__(self) -> str:
        return f"{self.code}: {self.detail}"


def _reason(failures) -> str:
    return "; ".join(str(f) for f in failures)


@dataclass(frozen=True)
class ServiceObservation:
    model: str
    state: str
    port: int
    base_url: str
    leader: ProcessIdentity
    tree: tuple[ProcessIdentity, ...]
    router: ProcessIdentity
    engine_model: str | None
    context: int | None
    live_state: str | None
    requests: int
    gpu_pids: tuple[int, ...]
    lease_holders: dict[str, tuple[int, ...]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> ServiceObservation:
        return cls(
            **{
                **d,
                "leader": ProcessIdentity.from_dict(d["leader"]),
                "router": ProcessIdentity.from_dict(d["router"]),
                "tree": tuple(ProcessIdentity.from_dict(p) for p in d["tree"]),
                "gpu_pids": tuple(d["gpu_pids"]),
                "lease_holders": {k: tuple(v) for k, v in d["lease_holders"].items()},
            }
        )


@dataclass(frozen=True)
class Discovery:
    """``service`` is set only when the served model passed every ownership check."""

    service: ServiceObservation | None
    failures: tuple[Failure, ...]
    running_models: tuple[str, ...] = ()

    @property
    def reason(self) -> str:
        return _reason(self.failures)


def discover(host) -> Discovery:
    """What the router serves now, with verified process, lease and GPU ownership."""
    try:
        running = host.router_running()
    except ProbeError as exc:
        return Discovery(None, (Failure(exc.code, exc.detail),))
    names = tuple(str(r.get("model")) for r in running)
    if not running:
        return Discovery(
            None, (Failure("NO_MODEL_SERVED", "router lists no running model"),)
        )
    if len(running) > 1:
        return Discovery(
            None, (Failure("AMBIGUOUS_SERVICE", f"router lists {list(names)}"),), names
        )
    run, name = running[0], names[0]

    def fail(code: str, detail: str) -> Discovery:
        return Discovery(None, (Failure(code, f"{name}: {detail}"),), names)

    if run.get("state") != "ready":
        return fail("NOT_READY", f"router state is {run.get('state')!r}")
    base_url = str(run.get("proxy") or "")
    try:
        port = urlsplit(base_url).port
    except ValueError:
        port = None
    if not port:
        return fail("NO_SERVICE_PORT", f"proxy {base_url!r} has no port")
    router = host.router_identity()
    if router is None:
        return fail("ROUTER_IDENTITY_UNKNOWN", "router unit has no live MainPID")
    pid = host.listener_pid(port)
    leader = host.process(pid) if pid else None
    if leader is None:
        return fail("NO_LISTENER", f"no live process listens on port {port}")
    tree = host.tree(leader.pid)
    pids = {p.pid for p in tree}

    failures: list[Failure] = []
    if leader.ppid != router.pid:
        failures.append(
            Failure(
                "NOT_ROUTER_CHILD",
                f"pid {leader.pid} has ppid {leader.ppid}, router is {router.pid}",
            )
        )
    if leader.cgroup is None or leader.cgroup != router.cgroup:
        failures.append(
            Failure(
                "CGROUP_MISMATCH",
                f"pid {leader.pid} is in {leader.cgroup!r}, router in {router.cgroup!r}",
            )
        )
    if leader.starttime < router.starttime:
        failures.append(
            Failure(
                "OLDER_THAN_ROUTER", f"pid {leader.pid} predates router {router.pid}"
            )
        )

    engine: dict = {}
    metrics: dict = {}
    try:
        metrics = host.engine_metrics(base_url)
        engine = metrics.get("engine") or {}
    except ProbeError as exc:
        failures.append(Failure(exc.code, exc.detail))

    apps = host.gpu_apps()
    if apps is None:
        failures.append(Failure("GPU_UNKNOWN", "GPU process query failed"))
    else:
        foreign = sorted({p for p, _ in apps} - pids)
        if foreign:
            failures.append(
                Failure(
                    "FOREIGN_GPU_PROCESS",
                    f"pids {foreign} are outside service tree {sorted(pids)}",
                )
            )
        if not pids & {p for p, _ in apps}:
            failures.append(
                Failure(
                    "GPU_NOT_OWNED", f"service tree {sorted(pids)} has no GPU process"
                )
            )

    holders: dict[str, tuple[int, ...]] = {}
    for path in host.lease_paths:
        lease = host.lease(path)
        holders[str(path)] = tuple(lease.holders)
        if lease.state != "HELD" or not lease.holders or not set(lease.holders) <= pids:
            failures.append(
                Failure(
                    "LEASE_NOT_OWNED",
                    f"{path} is {lease.state}, holders {list(lease.holders)}, "
                    f"service tree {sorted(pids)}",
                )
            )
    service = ServiceObservation(
        model=name,
        state="ready",
        port=port,
        base_url=base_url,
        leader=leader,
        tree=tree,
        router=router,
        engine_model=engine.get("model"),
        context=engine.get("max_context"),
        live_state=(metrics.get("live") or {}).get("state"),
        requests=len(metrics.get("requests") or []),
        gpu_pids=tuple(sorted(pids & {p for p, _ in apps or ()})),
        lease_holders=holders,
    )
    return Discovery(None if failures else service, tuple(failures), names)


# ------------------------------------------------------------------ planned stop


@dataclass(frozen=True)
class StopPolicy:
    quiet_seconds: float = 30.0
    timeout_seconds: float = 240.0
    poll_seconds: float = 2.0


@dataclass(frozen=True)
class StopReport:
    """``acted`` means the service may have been disturbed: restoration is required."""

    stopped: bool
    acted: bool
    method: str | None = None
    failures: tuple[Failure, ...] = ()
    target: ServiceObservation | None = None

    @property
    def reason(self) -> str:
        return _reason(self.failures)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stopped": self.stopped,
            "acted": self.acted,
            "method": self.method,
            "failures": [asdict(f) for f in self.failures],
            "target": self.target.to_dict() if self.target else None,
        }


def _identity_failures(
    original: ServiceObservation, now: ServiceObservation
) -> list[Failure]:
    out = []
    if now.engine_model != original.engine_model:
        out.append(
            Failure(
                "ENGINE_MODEL_MISMATCH",
                f"engine serves {now.engine_model!r}, "
                f"original was {original.engine_model!r}",
            )
        )
    if now.context is None or now.context != original.context:
        out.append(
            Failure(
                "CONTEXT_MISMATCH",
                f"context {now.context}, original was {original.context}",
            )
        )
    if now.leader.exe != original.leader.exe:
        out.append(
            Failure(
                "EXE_MISMATCH",
                f"{now.leader.exe!r}, original was {original.leader.exe!r}",
            )
        )
    return out


def stop_service(
    original: ServiceObservation,
    host,
    policy: StopPolicy = StopPolicy(),
    *,
    on_intent=None,
) -> StopReport:
    """Stop the original model's service, or explain exactly why nothing was touched.

    ``on_intent`` runs after all checks and before the action, so a durable
    "restoration required" record exists even if the caller dies in between.
    """

    def refuse(*failures: Failure, target=None) -> StopReport:
        return StopReport(False, False, None, tuple(failures), target)

    found = discover(host)
    if found.running_models and found.running_models != (original.model,):
        return refuse(
            Failure(
                "MODEL_CHANGED",
                f"campaign started with {original.model}, router now serves "
                f"{list(found.running_models)}; another client is using the router",
            )
        )
    if found.service is None:
        return refuse(*found.failures)
    target = found.service
    mismatch = _identity_failures(original, target)
    if mismatch:
        return refuse(*mismatch, target=target)

    # Quiet window: idle at every sample and no request completed in between.
    end = host.monotonic() + policy.quiet_seconds
    while True:
        try:
            metrics = host.engine_metrics(target.base_url)
        except ProbeError as exc:
            return refuse(Failure(exc.code, exc.detail), target=target)
        state = (metrics.get("live") or {}).get("state")
        count = len(metrics.get("requests") or [])
        if state != "idle" or count != target.requests:
            return refuse(
                Failure(
                    "ACTIVE_REQUESTS",
                    f"engine state {state!r}, requests {target.requests} -> {count} "
                    f"within the {policy.quiet_seconds:.0f}s quiet window",
                ),
                target=target,
            )
        if host.monotonic() >= end:
            break
        host.sleep(policy.poll_seconds)

    capabilities = host.router_capabilities()
    if on_intent:
        on_intent(target)
    if not target.leader.same_process(host.process(target.leader.pid)):
        return refuse(
            Failure(
                "IDENTITY_CHANGED",
                f"pid {target.leader.pid} is no longer the process "
                f"started at {target.leader.starttime}",
            ),
            target=target,
        )
    failures: list[Failure] = []
    method = "verified_sigterm"
    if capabilities.unload:
        method = "router_unload"
        try:
            host.router_unload(target.model, policy.timeout_seconds)
        except ProbeError as exc:
            failures.append(Failure(exc.code, exc.detail))
            method = "verified_sigterm"
    if method == "verified_sigterm":
        host.signal(target.leader, signal.SIGTERM)

    end = host.monotonic() + policy.timeout_seconds
    while True:
        pending = _still_held(target, host)
        if not pending:
            return StopReport(True, True, method, tuple(failures), target)
        if any(f.code in ("GPU_RETAKEN", "LEASE_RETAKEN") for f in pending):
            return StopReport(False, True, method, tuple(failures + pending), target)
        if host.monotonic() >= end:
            timeout = Failure(
                "STOP_TIMEOUT", f"not released within {policy.timeout_seconds:.0f}s"
            )
            return StopReport(
                False, True, method, tuple([*failures, timeout, *pending]), target
            )
        host.sleep(policy.poll_seconds)


def _still_held(target: ServiceObservation, host) -> list[Failure]:
    out = []
    old = {p.pid for p in target.tree}
    alive = [p.pid for p in target.tree if p.same_process(host.process(p.pid))]
    if alive:
        out.append(Failure("PROCESS_ALIVE", f"pids {alive}"))
    apps = host.gpu_apps()
    if apps is None:
        out.append(Failure("GPU_UNKNOWN", "GPU process query failed"))
    elif apps:
        foreign = sorted({p for p, _ in apps} - old)
        out.append(
            Failure("GPU_RETAKEN", f"pids {foreign} took the GPU")
            if foreign
            else Failure("GPU_BUSY", f"pids {sorted(p for p, _ in apps)}")
        )
    for path in host.lease_paths:
        lease = host.lease(path)
        if lease.state != "FREE":
            foreign = sorted(set(lease.holders) - old)
            out.append(
                Failure(
                    "LEASE_RETAKEN" if foreign else "LEASE_HELD",
                    f"{path} {lease.state} by {list(lease.holders)}",
                )
            )
    return out


# ------------------------------------------------------------------ restoration


@dataclass(frozen=True)
class RestorePolicy:
    """Independent of the campaign budget: an overrun must not starve restoration."""

    budget_seconds: float = 1200.0
    load_timeout_seconds: float = 600.0
    poll_seconds: float = 10.0
    confirmations: int = 3
    settle_seconds: float = 10.0
    max_triggers: int = 3


@dataclass(frozen=True)
class RestoreReport:
    restored: bool
    failures: tuple[Failure, ...] = ()
    service: ServiceObservation | None = None
    triggers: int = 0
    elapsed_seconds: float = 0.0
    history: tuple[str, ...] = field(default=())

    @property
    def reason(self) -> str:
        return _reason(self.failures)

    def to_dict(self) -> dict[str, Any]:
        return {
            "restored": self.restored,
            "failures": [asdict(f) for f in self.failures],
            "reason": self.reason or None,
            "triggers": self.triggers,
            "elapsed_seconds": round(self.elapsed_seconds, 1),
            "history": list(self.history),
            "service": self.service.to_dict() if self.service else None,
        }


def _ask(original: ServiceObservation, host, timeout: float) -> Failure | None:
    try:
        reply = host.chat(original.model, timeout)
    except ProbeError as exc:
        return Failure("INFERENCE_FAILED", exc.detail)
    message = ((reply.get("choices") or [{}])[0] or {}).get("message") or {}
    content = message.get("content") or ""
    return (
        None
        if "42" in content
        else Failure("INFERENCE_FAILED", f"unexpected reply {content[:80]!r}")
    )


def restore_service(
    original: ServiceObservation | None,
    host,
    policy: RestorePolicy = RestorePolicy(),
    *,
    config_hashes: dict[str, str] | None = None,
) -> RestoreReport:
    """Bring back exactly ``original`` within the budget, or report every open failure."""
    if original is None:
        return RestoreReport(
            False, (Failure("NO_ORIGINAL_RECORDED", "no verified original service"),)
        )
    start = host.monotonic()
    end = start + policy.budget_seconds
    history: list[str] = []
    triggers = streak = 0
    answered: ProcessIdentity | None = None
    previous: ProcessIdentity | None = None
    failures: list[Failure] = []

    def report(ok: bool, service=None) -> RestoreReport:
        return RestoreReport(
            ok,
            () if ok else tuple(failures),
            service,
            triggers,
            host.monotonic() - start,
            tuple(history),
        )

    while True:
        found = discover(host)
        failures = []
        wait = policy.poll_seconds
        if found.running_models and found.running_models != (original.model,):
            failures = [
                Failure(
                    "OTHER_MODEL_IN_USE",
                    f"router serves {list(found.running_models)}, original is {original.model}; "
                    "not evicting another client's model",
                )
            ]
            streak, answered = 0, None
        elif found.failures and found.failures[0].code == "NO_MODEL_SERVED":
            streak, answered = 0, None
            failures = _blockers(host)
            if not failures and triggers >= policy.max_triggers:
                failures = [
                    Failure(
                        "INFERENCE_FAILED",
                        f"{triggers} load attempts did not keep the model served",
                    )
                ]
                failures += [Failure("LAST_ATTEMPT", history[-1])] if history else []
                return report(False)
            if not failures:
                triggers += 1
                problem = _ask(
                    original,
                    host,
                    min(policy.load_timeout_seconds, max(1.0, end - host.monotonic())),
                )
                if problem:
                    failures, streak = [problem], 0
                else:
                    current = discover(host)
                    answered = current.service.leader if current.service else None
                    wait = 0.0
        elif found.service is None:
            failures, streak = list(found.failures), 0
        else:
            service = found.service
            failures = _identity_failures(original, service)
            failures += [
                Failure("CONFIG_DRIFT", path)
                for path, digest in (config_hashes or {}).items()
                if host.config_hash(path) != digest
            ]
            if not failures and not service.leader.same_process(answered):
                problem = _ask(
                    original,
                    host,
                    min(policy.load_timeout_seconds, max(1.0, end - host.monotonic())),
                )
                if problem:
                    failures = [problem]
                else:
                    answered = service.leader
            if failures:
                streak = 0
            else:
                streak = streak + 1 if service.leader.same_process(previous) else 1
                previous = service.leader
                if streak >= policy.confirmations:
                    return report(True, service)
                wait = policy.settle_seconds
        note = _reason(failures) or (
            f"confirmed {streak}/{policy.confirmations}" if streak else "load answered"
        )
        if not history or history[-1] != note:
            history.append(note)
        if host.monotonic() + wait > end:
            if not failures:
                failures = [
                    Failure(
                        "RESTORE_TIMEOUT",
                        f"only {note} within {policy.budget_seconds:.0f}s",
                    )
                ]
            return report(False)
        host.sleep(wait)


def _blockers(host) -> list[Failure]:
    """Why a load must not be requested yet: a lease or the GPU is not free."""
    out = []
    apps = host.gpu_apps()
    if apps is None:
        out.append(Failure("GPU_UNKNOWN", "GPU process query failed"))
    elif apps:
        out.append(Failure("GPU_BUSY", f"pids {sorted(p for p, _ in apps)}"))
    for path in host.lease_paths:
        lease = host.lease(path)
        if lease.state != "FREE":
            out.append(
                Failure("LEASE_HELD", f"{path} {lease.state} by {list(lease.holders)}")
            )
    return out
