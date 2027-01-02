"""Campaign watchdog: survives the worker, cleans up, restores and finalizes evidence.

It runs as its own systemd user unit from a frozen copy of the standard-library
modules, so neither the worker's death nor a repository change affects it. It is
the last writer of a campaign: evidence is hashed here, after everyone else exited.

Worker and watchdog share small atomic JSON files in the campaign directory:

* ``watchdog-config.json``   who the worker is and when it is overdue
* ``watchdog-ready.json``    written by the running watchdog, checked when arming
* ``recovery-state.json``    whether a service was disturbed and must come back
* ``owned-processes.json``   identities the worker launched and must not outlive it
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from optimizer_platform.integrations.benchmarks import campaign_evidence as evidence
from optimizer_platform.integrations.benchmarks.host_probe import (
    HostProbe,
    ProcessIdentity,
)
from optimizer_platform.integrations.benchmarks.service_recovery import (
    RestorePolicy,
    ServiceObservation,
    restore_service,
)

FROZEN_MODULES = (
    "host_probe.py",
    "service_recovery.py",
    "campaign_evidence.py",
    "campaign_watchdog.py",
)
_PACKAGE = Path("optimizer_platform/integrations/benchmarks")
CONFIG, READY = "watchdog-config.json", "watchdog-ready.json"
RECOVERY, OWNED = "recovery-state.json", "owned-processes.json"


class WatchdogError(RuntimeError):
    pass


# ------------------------------------------------------------------ shared state


@dataclass(frozen=True)
class WatchdogConfig:
    worker: ProcessIdentity
    hard_deadline: float  # CLOCK_MONOTONIC, comparable between processes of one boot
    router_url: str
    router_unit: str
    lease_paths: tuple[str, ...]
    progress_mirror: str | None = None


def write_config(d: Path, config: WatchdogConfig) -> None:
    evidence.atomic_write_json(Path(d) / CONFIG, asdict(config))


def read_config(d: Path) -> WatchdogConfig:
    raw = evidence.read_json(Path(d) / CONFIG)
    if not isinstance(raw, dict):
        raise WatchdogError(f"{CONFIG} is missing or unreadable")
    return WatchdogConfig(
        **{
            **raw,
            "worker": ProcessIdentity.from_dict(raw["worker"]),
            "lease_paths": tuple(raw["lease_paths"]),
        }
    )


def require_restoration(
    d: Path, original: ServiceObservation, config_hashes: dict[str, str]
) -> None:
    """Durable statement, made before the stop, that ``original`` must come back."""
    evidence.atomic_write_json(
        Path(d) / RECOVERY,
        {
            "restore_needed": True,
            "restored": False,
            "original": original.to_dict(),
            "config_hashes": config_hashes,
        },
    )


def restoration_done(d: Path) -> None:
    state = evidence.read_json(Path(d) / RECOVERY, {})
    evidence.atomic_write_json(Path(d) / RECOVERY, {**state, "restored": True})


def withdraw_restoration(d: Path, previous: dict[str, Any]) -> None:
    """The announced stop was refused before anything was touched: back to the earlier state."""
    evidence.atomic_write_json(Path(d) / RECOVERY, previous)


def recovery_state(d: Path) -> dict[str, Any]:
    path = Path(d) / RECOVERY
    if not path.exists():
        return {"restore_needed": False, "restored": False}
    state = evidence.read_json(path)
    # Unreadable state means a stop may have happened: report it, do not assume "untouched".
    return (
        state
        if isinstance(state, dict)
        else {"restore_needed": True, "restored": False}
    )


def restore_recorded(
    d: Path, host, policy: RestorePolicy, *, by: str
) -> dict[str, Any]:
    """Run one restoration from the recorded state and keep its full report."""
    state = recovery_state(d)
    original = (
        ServiceObservation.from_dict(state["original"])
        if state.get("original")
        else None
    )
    report = restore_service(
        original, host, policy, config_hashes=state.get("config_hashes") or {}
    )
    result = {**report.to_dict(), "by": by}
    number = len(list(Path(d).glob("restore-report-*.json"))) + 1
    evidence.atomic_write_json(Path(d) / f"restore-report-{number:02d}.json", result)
    if report.restored:
        restoration_done(d)
    return result


class OwnedProcesses:
    """Identities launched by the campaign; an entry stays until that process is dead."""

    def __init__(self, d: Path):
        self.path = Path(d) / OWNED

    def all(self) -> list[ProcessIdentity]:
        return [
            ProcessIdentity.from_dict(p)
            for p in evidence.read_json(self.path, []) or []
        ]

    def _save(self, items: list[ProcessIdentity]) -> None:
        evidence.atomic_write_json(self.path, [p.to_dict() for p in items])

    def add(self, *identities: ProcessIdentity | None) -> None:
        known = self.all()
        new = [p for p in identities if p and not any(p.same_process(k) for k in known)]
        if new:
            self._save(known + new)

    def add_tree(self, host, pid: int) -> None:
        self.add(*host.tree(pid))

    def alive(self, host) -> list[ProcessIdentity]:
        return [p for p in self.all() if p.same_process(host.process(p.pid))]

    def terminate(self, host, *, grace_seconds: float = 20.0) -> list[ProcessIdentity]:
        """TERM then KILL exactly the recorded processes; returns survivors."""
        for p in self.alive(host):
            self.add_tree(host, p.pid)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for p in self.alive(host):
                host.signal(p, sig)
            end = host.monotonic() + grace_seconds
            while self.alive(host) and host.monotonic() < end:
                host.sleep(0.5)
        survivors = self.alive(host)
        if self.path.exists():
            self._save(survivors)
        return survivors


# ------------------------------------------------------------------ supervision


def supervise(
    d: Path,
    host,
    *,
    poll_seconds: float = 5.0,
    kill_grace_seconds: float = 120.0,
    restore_policy: RestorePolicy = RestorePolicy(),
    restore_attempts: int = 3,
) -> int:
    d = Path(d)
    config = read_config(d)
    worker = config.worker
    evidence.atomic_write_json(d / READY, {"identity": _self_identity(host)})

    def worker_alive() -> bool:
        return worker.same_process(host.process(worker.pid))

    overdue = False
    while worker_alive():
        if host.monotonic() >= config.hard_deadline:
            overdue = True
            host.signal(worker, signal.SIGTERM)
            end = host.monotonic() + kill_grace_seconds
            while worker_alive() and host.monotonic() < end:
                host.sleep(poll_seconds)
            if worker_alive():
                host.signal(worker, signal.SIGKILL)
        host.sleep(poll_seconds)

    survivors = OwnedProcesses(d).terminate(host)
    previous = evidence.read_json(d / "PROGRESS.json", {}) or {}
    state = recovery_state(d)
    fields: dict[str, Any] = {}
    if state.get("restore_needed") and not state.get("restored"):
        fields["restored_by"] = "watchdog"
        for attempt in range(restore_attempts):
            fields["restore"] = restore_recorded(d, host, restore_policy, by="watchdog")
            if fields["restore"]["restored"]:
                break
            if attempt + 1 < restore_attempts:
                host.sleep(poll_seconds)
        state = recovery_state(d)
    restored = bool(state.get("restored"))
    if fields or not previous.get("terminal"):
        completed = previous.get("phase") in (
            evidence.COMPLETED,
            evidence.COMPLETED_RESTORE_FAILED,
        )
        if not previous.get("terminal"):
            fields["abort_reason"] = previous.get("abort_reason") or (
                "worker exceeded the hard deadline"
                if overdue
                else "worker ended without a terminal state"
            )
        carried = {
            k: v
            for k, v in previous.items()
            if k not in ("schema", "phase", "terminal", "revision", "updated")
        }
        if survivors:
            fields["unterminated_processes"] = [p.to_dict() for p in survivors]
        doc = evidence.write_progress(
            d / "PROGRESS.json",
            terminal=True,
            phase=evidence.terminal_phase(
                completed=completed,
                restored=restored,
                restore_needed=bool(state.get("restore_needed")),
            ),
            **{"campaign": str(d), **carried, **fields},
        )
        mirror_progress(config.progress_mirror, doc)
    try:
        evidence.finalize_evidence(d)
    except evidence.EvidenceError as exc:
        print(f"watchdog: evidence not finalized: {exc}", file=sys.stderr, flush=True)
        return 1
    return 1 if survivors or (state.get("restore_needed") and not restored) else 0


def mirror_progress(path: str | None, doc: dict, *, claim: bool = False) -> None:
    """Copy progress to the shared location unless a newer campaign owns it."""
    if not path:
        return
    current = evidence.read_json(path, {}) or {}
    if claim or current.get("campaign") in (None, doc.get("campaign")):
        evidence.atomic_write_json(path, doc)


def _self_identity(host) -> dict[str, Any] | None:
    me = host.process(os.getpid())
    return me.to_dict() if me else None


# ------------------------------------------------------------------ frozen copy and arming

_RUNNER = """import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from optimizer_platform.integrations.benchmarks.campaign_watchdog import main
sys.exit(main(sys.argv[1:]))
"""


def freeze_code(d: Path) -> Path:
    """Copy the watchdog's modules into the campaign; returns the runner script."""
    root = Path(d) / "recovery_code"
    package = root / _PACKAGE
    package.mkdir(parents=True)
    for depth in range(1, len(_PACKAGE.parts) + 1):
        root.joinpath(*_PACKAGE.parts[:depth], "__init__.py").write_text("")
    for name in FROZEN_MODULES:
        shutil.copyfile(Path(__file__).parent / name, package / name)
    runner = root / "run_watchdog.py"
    runner.write_text(_RUNNER)
    return runner


def unit_command(runner: Path, d: Path, unit: str) -> list[str]:
    return [
        "systemd-run",
        "--user",
        f"--unit={unit}",
        "--collect",
        "--",
        "/usr/bin/python3",
        "-I",
        "-B",
        str(runner),
        str(d),
    ]


def is_alive(d: Path, host) -> bool:
    raw = (evidence.read_json(Path(d) / READY, {}) or {}).get("identity")
    if not raw:
        return False
    identity = ProcessIdentity.from_dict(raw)
    return identity.same_process(host.process(identity.pid))


def arm(
    d: Path, host, *, unit: str, run=subprocess.run, timeout_seconds: float = 30.0
) -> ProcessIdentity:
    """Start the watchdog and prove it runs independently, or raise. No fallback."""
    try:
        return _arm(Path(d), host, unit, run, timeout_seconds)
    except Exception:
        # Our own unit only: a half-armed watchdog must not write into the campaign later.
        run(
            ["systemctl", "--user", "stop", f"{unit}.service"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        raise


def _arm(d: Path, host, unit: str, run, timeout_seconds: float) -> ProcessIdentity:
    runner = freeze_code(d)
    started = run(
        unit_command(runner, d, unit), capture_output=True, text=True, timeout=30
    )
    if started.returncode != 0:
        raise WatchdogError(f"systemd-run failed: {started.stderr.strip()[:200]}")
    end = host.monotonic() + timeout_seconds
    while not is_alive(d, host):
        if host.monotonic() >= end:
            raise WatchdogError(f"watchdog not ready within {timeout_seconds:.0f}s")
        host.sleep(0.5)
    identity = ProcessIdentity.from_dict(evidence.read_json(d / READY)["identity"])
    shown = run(
        ["systemctl", "--user", "show", unit, "-p", "MainPID", "--value"],
        capture_output=True,
        text=True,
        timeout=10,
    ).stdout.strip()
    if shown != str(identity.pid):
        raise WatchdogError(
            f"unit {unit} has MainPID {shown!r}, watchdog reported {identity.pid}"
        )
    if identity.cgroup is None or identity.cgroup == read_config(d).worker.cgroup:
        raise WatchdogError("watchdog shares the worker's cgroup and would die with it")
    return identity


def main(argv: list[str]) -> int:
    if argv == ["--self-check"]:
        print(__file__)
        return 0
    d = Path(argv[0])
    config = read_config(d)
    host = HostProbe(
        router_url=config.router_url,
        router_unit=config.router_unit,
        lease_paths=config.lease_paths,
    )
    return supervise(d, host)
