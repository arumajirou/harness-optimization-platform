"""CLI entry points for the fake MVP and persistent experiment lifecycle."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from optimizer_platform.bootstrap.fake_experiment import (
    _fake_pairs,
    build_experiment_runner,
    run_fake_experiment,
)
from optimizer_platform.bootstrap.runtime import (
    build_executable_application,
    load_runtime_config,
)
from optimizer_platform.contracts.execution import (
    NOT_APPLICABLE,
    CostBreakdown,
    ExecutionNotStarted,
)
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.integrations.fakes import FakeOptimizerA, FakeOptimizerB
from optimizer_platform.integrations.models.local_server import (
    LocalModelServer,
    ModelServerConfig,
    ModelServerRunner,
)
from optimizer_platform.modules.evaluation.domain import GatePolicy
from optimizer_platform.modules.registry.domain import HarnessVersion

DEFAULT_DB = Path("var/db/platform.sqlite")


def _print(payload: dict[str, Any] | list[Any]) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="optimizer-platform")
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB, help="SQLite database path"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    from optimizer_platform.interfaces.cli.benchmarks import (
        add_parser as add_benchmark_parser,
    )

    add_benchmark_parser(sub)

    run = sub.add_parser("fake-run", help="run the in-memory fake experiment")
    run.add_argument("--budget", type=int, default=10_000_000)
    run.add_argument("--floor", type=float, default=0.8)
    run.add_argument("--baseline-quality", type=float, default=0.9)
    run.add_argument("--candidate-quality", type=float, default=0.92)
    sub.add_parser("fake-demo", help="run all reproducible fake acceptance scenarios")

    exp = sub.add_parser("experiment", help="experiment lifecycle")
    exp_sub = exp.add_subparsers(dest="exp_command", required=True)
    create = exp_sub.add_parser(
        "create", help="create an experiment and persist candidate versions"
    )
    create.add_argument("--id", required=True)
    create.add_argument("--budget", type=int, default=10_000_000)
    create.add_argument("--floor", type=float, default=0.8)
    create.add_argument("--tolerance", type=float, default=0.0)
    create.add_argument("--min-samples", type=int, default=5)
    create.add_argument("--sample-count", type=int, default=10)
    create.add_argument("--baseline-quality", type=float, default=0.9)
    create.add_argument("--candidate-quality", type=float, default=0.92)
    create.add_argument("--cost-known", action="store_true", default=True)
    create.add_argument("--cost-unknown", dest="cost_known", action="store_false")
    create.add_argument("--baseline-cost", type=int, default=600_000)
    create.add_argument("--candidate-cost", type=int, default=500_000)
    create.add_argument("--min-cost-reduction", type=float, default=0.0)
    create.add_argument("--confidence-level", type=float, default=0.95)
    create.add_argument("--reservation", type=int, default=1_000_000)
    create.add_argument("--optimizer", choices=("none", "a", "b"), default="none")
    create.add_argument(
        "--paired-outcomes", help="JSON list of {task_id, baseline, candidate}"
    )
    create.add_argument("--baseline-model", default="baseline")
    create.add_argument("--candidate-model", default="candidate")
    create.add_argument("--prompt", default="p1")

    run_p = exp_sub.add_parser("run", help="run or resume an experiment")
    run_p.add_argument("--id", required=True)
    run_p.add_argument(
        "--model-server",
        type=Path,
        help="JSON config; start this local model server first if it is down",
    )
    run_p.add_argument(
        "--runtime-config",
        type=Path,
        help="validated executable runtime JSON; uses local or loopback-only adapters",
    )
    status_p = exp_sub.add_parser("status", help="show experiment, trials, and budget")
    status_p.add_argument("--id", required=True)

    server = sub.add_parser("model-server", help="local model server startup recovery")
    server_sub = server.add_subparsers(dest="server_command", required=True)
    ensure = server_sub.add_parser(
        "ensure", help="start the server if it is down and wait until healthy"
    )
    ensure.add_argument("--config", type=Path, required=True)

    watch = server_sub.add_parser(
        "watch", help="supervise services: restart on abnormal exit only"
    )
    watch.add_argument("--config", type=Path, required=True)
    watch.add_argument("--once", action="store_true", help="run one pass and exit")
    watch.add_argument(
        "--interval", type=float, default=30.0, help="seconds between passes"
    )
    for name, text in (
        ("watch-stop", "record an intentional stop; no restart follows"),
        ("watch-resume", "clear the intentional stop and the restart budget"),
    ):
        item = server_sub.add_parser(name, help=text)
        item.add_argument("--config", type=Path, required=True)
        item.add_argument("--name", required=True)

    dep = sub.add_parser(
        "deployment", help="active/previous references and CAS promotion"
    )
    dep_sub = dep.add_subparsers(dest="dep_command", required=True)
    promote = dep_sub.add_parser(
        "promote", help="promote a registered, evaluated candidate"
    )
    promote.add_argument("--hash", required=True)
    promote.add_argument("--evaluated", default=None)
    promote.add_argument("--generation", type=int, default=None)
    dep_sub.add_parser("rollback", help="restore the previous healthy version")
    dep_sub.add_parser("status", help="show active/previous/generation and history")

    ev = sub.add_parser("evaluation", help="quality/cost comparison")
    ev_sub = ev.add_subparsers(dest="ev_command", required=True)
    compare = ev_sub.add_parser(
        "compare", help="compare persisted baseline and candidate evidence"
    )
    compare.add_argument("--id", required=True)

    cand = sub.add_parser("candidate", help="immutable candidate versions")
    cand_sub = cand.add_subparsers(dest="cand_command", required=True)
    show = cand_sub.add_parser("show", help="show a candidate version payload")
    show.add_argument("--hash", required=True)
    integrations = sub.add_parser(
        "integrations", help="OSS adapter capability and verification status"
    )
    integrations_sub = integrations.add_subparsers(
        dest="integrations_command", required=True
    )
    integrations_sub.add_parser("status", help="show fixed-version adapter status")
    acceptance = sub.add_parser(
        "acceptance", help="acceptance ledger entries and category progress"
    )
    acceptance_sub = acceptance.add_subparsers(dest="acceptance_command", required=True)
    acceptance_sub.add_parser(
        "status", help="show ledger entries and per-category progress"
    )
    status_v2 = acceptance_sub.add_parser(
        "status-v2",
        help="v2 per-product aggregation (O01–O08 × C01–C10); display exit is separate from release eligibility",
    )
    status_v2.add_argument(
        "--ledger",
        type=Path,
        default=None,
        help="explicit v1 ledger path; an explicit-path failure is never hidden behind the default",
    )
    status_v2.add_argument(
        "--strict",
        action="store_true",
        help="return non-zero while any required release condition is unmet (experimental)",
    )

    runtime = sub.add_parser("runtime", help="model runtime lifecycle (supervisor-owned units)")
    rt_sub = runtime.add_subparsers(dest="runtime_command", required=True)
    rt_sub.add_parser("status", help="show runtime state")
    rt_ens = rt_sub.add_parser("ensure", help="idempotently ensure a model worker is running")
    rt_ens.add_argument("--model", required=True)
    rt_stop = rt_sub.add_parser("stop", help="graceful stop: drain then stop the owned unit")
    rt_stop.add_argument("--model", required=True)
    rt_switch = rt_sub.add_parser("switch", help="switch resident model (one-time approval required)")
    rt_switch.add_argument("--to", required=True)
    rt_switch.add_argument("--request-id", default=None)
    rt_sub.add_parser("recover", help="crash recovery: sweep stale leases, reclaim orphan workers")
    rt_audit = rt_sub.add_parser("audit", help="show runtime audit events")
    rt_audit.add_argument("--tail", type=int, default=None)
    vc = sub.add_parser("verify-cache", help="SHA-bound verification evidence cache")
    vc_sub = vc.add_subparsers(dest="vc_command", required=True)
    _vc_statuses = ["passed", "failed", "skipped", "not_run", "stale"]
    vc_rec = vc_sub.add_parser("record", help="record a verification result for this tree")
    vc_rec.add_argument("--repo", type=Path, required=True)
    vc_rec.add_argument("--selection", nargs="*", default=[])
    vc_rec.add_argument("--status", default="passed", choices=_vc_statuses)
    vc_rec.add_argument("--cache-dir", type=Path, default=None)
    vc_chk = vc_sub.add_parser("check", help="check a cached verification result")
    vc_chk.add_argument("--repo", type=Path, required=True)
    vc_chk.add_argument("--selection", nargs="*", default=[])
    vc_chk.add_argument("--expect", default=None, choices=_vc_statuses)
    vc_chk.add_argument("--cache-dir", type=Path, default=None)
    st = sub.add_parser("select-tests", help="incremental test selection (P04)")
    st.add_argument("--repo", type=Path, required=True)
    st.add_argument("--changed", nargs="+", required=True)
    st.add_argument("--evidence", type=Path, default=None)
    for _rt_parser in rt_sub.choices.values():
        _rt_parser.add_argument("--config", required=True, help="runtime JSON config path")
    return parser


def _cost_from_args(total_micro_usd: int | None) -> CostBreakdown:
    """Declare scalar CLI costs as target-agent-only when they are known."""

    if total_micro_usd is None:
        return CostBreakdown()
    return CostBreakdown(
        target_agent=total_micro_usd,
        candidate_generation=NOT_APPLICABLE,
        reflection=NOT_APPLICABLE,
        judge=NOT_APPLICABLE,
        retries=NOT_APPLICABLE,
        local_compute=NOT_APPLICABLE,
    )


def _details_from_args(args: argparse.Namespace) -> dict[str, Any]:
    if args.paired_outcomes:
        pairs = json.loads(args.paired_outcomes)
        if not isinstance(pairs, list):
            raise ValueError("--paired-outcomes must be a JSON list")
    else:
        pairs = [
            {
                "task_id": pair.task_id,
                "baseline": pair.baseline,
                "candidate": pair.candidate,
                "task_revision": pair.task_revision,
                "baseline_verifier_success": pair.baseline_verifier_success,
                "candidate_verifier_success": pair.candidate_verifier_success,
            }
            for pair in _fake_pairs(
                args.baseline_quality, args.candidate_quality, args.sample_count
            )
        ]
    return {
        "paired_outcomes": pairs,
        "baseline_outcomes": [
            {
                "task_id": str(pair["task_id"]),
                "score": pair["baseline"],
                "task_revision": pair.get("task_revision", "r1"),
                "success": pair.get("baseline_verifier_success"),
            }
            for pair in pairs
        ],
        "baseline_cost": _cost_from_args(args.baseline_cost),
        "candidate_cost": _cost_from_args(
            None if not args.cost_known else args.candidate_cost
        ),
        "min_cost_reduction": args.min_cost_reduction,
        "confidence_level": args.confidence_level,
        "sample_count": len(pairs),
        "reservation_micro_usd": args.reservation,
        "optimizer_enabled": args.optimizer != "none",
        "optimizer_source": args.optimizer,
    }


def _create_from_args(store: SqliteStore, args: argparse.Namespace) -> None:
    store.create_experiment(
        experiment_id=args.id,
        baseline={"model_ref": args.baseline_model, "prompt_ref": args.prompt},
        candidate={"model_ref": args.candidate_model, "prompt_ref": args.prompt},
        budget_limit=args.budget,
        quality_floor=args.floor,
        tolerance=args.tolerance,
        min_samples=args.min_samples,
        baseline_quality=args.baseline_quality,
        candidate_quality=args.candidate_quality,
        cost_known=args.cost_known,
        details=_details_from_args(args),
    )


def _optimizer_for(spec: dict[str, Any]):
    source = spec.get("optimizer_source", "none")
    if source == "a":
        return FakeOptimizerA(options=[{"prompt_ref": "p-optimized-a"}], feedback=[1.0])
    if source == "b":
        return FakeOptimizerB(
            options=[{"reasoning_policy": {"budget": 2}}], feedback=[1.0]
        )
    return None


def _run(
    store: SqliteStore,
    experiment_id: str,
    model_server: Path | None = None,
    runtime_config: Path | None = None,
) -> dict[str, Any]:
    spec = store.get_experiment(experiment_id)
    if spec is None:
        raise KeyError(f"unknown experiment {experiment_id}")
    if runtime_config is not None:
        if model_server is not None:
            raise ValueError(
                "--runtime-config and --model-server are mutually exclusive"
            )
        application = build_executable_application(
            store, experiment_id, load_runtime_config(runtime_config)
        )
        result = application.run_executable(experiment_id)
    else:
        application = build_experiment_runner(
            store, experiment_id, optimizer=_optimizer_for(spec)
        )
        if model_server is not None:
            server = LocalModelServer(ModelServerConfig.load(model_server))
            application.runner = ModelServerRunner(application.runner, server)
        result = application.run(experiment_id)
    return {
        "gate": result.gate_status,
        "reasons": list(result.reasons),
        "resumed": result.resumed,
        "candidate_hash": result.candidate_hash,
        "promoted": result.promoted,
        "trial_count": len(store.list_trials(experiment_id)),
    }


def _demo_create(
    store: SqliteStore,
    experiment_id: str,
    optimizer: str,
    candidate_score: int,
    min_samples: int,
) -> None:
    if store.get_experiment(experiment_id) is not None:
        return
    pairs = _fake_pairs(1.0, float(candidate_score), 10)
    store.create_experiment(
        experiment_id=experiment_id,
        baseline={"model_ref": "base", "prompt_ref": "p"},
        candidate={"model_ref": "candidate", "prompt_ref": "p"},
        budget_limit=10_000_000,
        quality_floor=0.5,
        tolerance=0.0,
        min_samples=min_samples,
        baseline_quality=1.0,
        candidate_quality=float(candidate_score),
        details={
            "paired_outcomes": [
                {
                    "task_id": p.task_id,
                    "baseline": p.baseline,
                    "candidate": p.candidate,
                    "task_revision": p.task_revision,
                    "baseline_verifier_success": p.baseline_verifier_success,
                    "candidate_verifier_success": p.candidate_verifier_success,
                }
                for p in pairs
            ],
            "baseline_outcomes": [
                {
                    "task_id": p.task_id,
                    "score": p.baseline,
                    "task_revision": p.task_revision,
                    "success": p.baseline_verifier_success,
                }
                for p in pairs
            ],
            "baseline_cost": _cost_from_args(600_000),
            "candidate_cost": _cost_from_args(500_000),
            "optimizer_enabled": optimizer != "none",
            "optimizer_source": optimizer,
            "reservation_micro_usd": 1_000_000,
        },
    )


def _fake_demo(db: Path) -> tuple[int, dict[str, Any]]:
    db.parent.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(db)
    try:
        _demo_create(store, "optimizer-a", "a", 1, 2)
        _demo_create(store, "optimizer-b", "b", 1, 2)
        _demo_create(store, "rejected", "none", 0, 2)
        _demo_create(store, "hold", "none", 1, 20)
        if store.active() is None:
            spec = store.get_experiment("optimizer-a")
            assert (
                spec is not None
            )  # freshly created above; keeps mypy narrowing honest
            store.promote(
                spec["baseline_hash"],
                spec["baseline_hash"],
                store.load_deployment().generation,
            )

        optimizer_a = _run(store, "optimizer-a")
        restart = _run(store, "optimizer-a")
        optimizer_b = _run(store, "optimizer-b")
        rejected = _run(store, "rejected")
        hold = _run(store, "hold")
        deployment = store.rollback()
        payload = {
            "optimizer_a": optimizer_a,
            "optimizer_b": optimizer_b,
            "rejected": rejected,
            "hold": hold,
            "restart": restart,
            "rollback": {
                "active": deployment.active_hash,
                "generation": deployment.generation,
            },
        }
        ok = (
            optimizer_a["gate"] == "PASS"
            and optimizer_b["gate"] == "PASS"
            and optimizer_a["candidate_hash"] != optimizer_b["candidate_hash"]
            and rejected["gate"] == "FAIL"
            and hold["gate"] == "INCONCLUSIVE"
            and restart["resumed"]
            and restart["trial_count"] == 1
            and deployment.active_hash is not None
        )
        return (0 if ok else 1), payload
    finally:
        store.close()


def _ensure_model_server(config_path: Path) -> int:
    try:
        status = LocalModelServer(ModelServerConfig.load(config_path)).ensure_ready()
    except ExecutionNotStarted as exc:
        _print({"state": "start_failed", "error": str(exc)})
        return 1
    except (OSError, ValueError) as exc:
        _print({"state": "invalid_config", "error": str(exc)})
        return 2
    _print({"state": status.state, "attempts": status.attempts, "pid": status.pid})
    return 0


def _watch(args: argparse.Namespace) -> int:
    import time

    from optimizer_platform.integrations.models.service_watchdog import (
        ServiceWatchdog,
        load_watch_config,
    )

    state_dir, targets = load_watch_config(args.config)
    dog = ServiceWatchdog(state_dir, targets)
    if args.server_command in {"watch-stop", "watch-resume"}:
        if args.server_command == "watch-stop":
            dog.intentional_stop(args.name)
        else:
            dog.resume(args.name)
        _print({"name": args.name, "action": args.server_command})
        return 0
    while True:
        _print({"pass": dog.check_once()})
        if args.once:
            return 0
        time.sleep(args.interval)


def _build_workers(config: dict):
    """Worker control factory; e2e tests monkeypatch this hook (never systemd in tests)."""
    from optimizer_platform.interfaces.cli.runtime_workers import SystemdWorkerControl

    return SystemdWorkerControl(prefix=tuple(config.get("systemctl_prefix", ["systemctl", "--user"])))


def _build_runtime(config_path: str):
    import json
    from pathlib import Path

    from optimizer_platform.infrastructure.persistence.lease_store import (
        SqliteLeaseStore,
    )
    from optimizer_platform.modules.operations.gpu_lease_store import PersistentGpuLease
    from optimizer_platform.modules.operations.model_registry import (
        AdapterEntry,
        ModelEntry,
        ModelRegistry,
    )
    from optimizer_platform.modules.operations.runtime_audit import (
        AuditJournal,
        RuntimeAuditor,
    )
    from optimizer_platform.modules.operations.runtime_state import RuntimeStateStore
    from optimizer_platform.modules.operations.runtime_supervisor import (
        RuntimeSupervisor,
    )

    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    state_dir = Path(cfg["state_dir"])
    state_dir.mkdir(parents=True, exist_ok=True)
    registry = ModelRegistry()
    for m in cfg["models"]:
        registry.register(
            ModelEntry(
                name=m["name"],
                sha256=m["sha256"],
                vram_mib=m["vram_mib"],
                startup_timeout_seconds=m["startup_timeout_seconds"],
                adapters=tuple(
                    AdapterEntry(name=a["name"], sha256=a["sha256"], scale=a.get("scale", 1.0))
                    for a in m.get("adapters", [])
                ),
                # J-06 effective-configuration fields (optional; legacy configs
                # keep working through the dataclass defaults — migration-safe)
                quantization=m.get("quantization", ""),
                context_tokens=m.get("context_tokens"),
                kv_cache=m.get("kv_cache", ""),
                speculative_decoding=m.get("speculative_decoding", ""),
                engine_args=tuple(m.get("engine_args", ())),
            )
        )
    for alias, canonical in (cfg.get("aliases") or {}).items():
        registry.register_alias(alias, canonical)
    lease = PersistentGpuLease(
        SqliteLeaseStore(cfg.get("lease_db", state_dir / "lease.sqlite3")),
        budget_mib=cfg.get("gpu_budget_mib", 16384),
        ttl_seconds=cfg.get("lease_ttl_seconds", 300.0),
    )
    supervisor = RuntimeSupervisor(
        registry=registry,
        lease=lease,
        state_store=RuntimeStateStore(cfg.get("state_file", state_dir / "state.json")),
        workers=_build_workers(cfg),
        max_restarts=cfg.get("max_restarts", 5),
    )
    auditor = RuntimeAuditor(cfg.get("audit", state_dir / "audit.jsonl"))
    journal = AuditJournal(cfg.get("journal", state_dir / "audit-journal.jsonl"))
    return supervisor, auditor, journal


def _lifecycle_payload(payload: dict, auditor, journal) -> dict:
    """J-04: surface audit evidence gaps on lifecycle commands (fail-open stays)."""
    if auditor.write_failures or journal.write_failures:
        payload["audit_gaps"] = {
            "auditor": auditor.gaps_snapshot(),
            "journal": journal.gaps_snapshot(),
        }
    return payload


def _runtime(args) -> int:
    from optimizer_platform.modules.operations.model_residency import (
        DrainTimeout,
        LeaseDenied,
        TransitionDenied,
    )
    from optimizer_platform.modules.operations.runtime_state import InvalidTransition
    from optimizer_platform.modules.operations.runtime_supervisor import SupervisorError

    try:
        supervisor, auditor, journal = _build_runtime(args.config)
    except (OSError, ValueError, KeyError) as exc:
        _print({"error": f"invalid config: {exc}"})
        return 2
    command = args.runtime_command
    try:
        if command == "status":
            _print(supervisor.status())
            return 0
        if command == "ensure":
            model = supervisor.ensure_model(args.model)
            auditor.emit("ensure_model", model=model, result="ok")
            journal.append("ModelStartRequested", model_id=model, result="ok")
            _print(_lifecycle_payload({"model": model}, auditor, journal))
            return 0
        if command == "stop":
            model = supervisor.stop_model(args.model)
            status = supervisor.status()
            if status["phase"] != "stopped":
                # J-03: never report a successful stop without verified release
                auditor.emit(
                    "stop_model", model=model, result="verification_failed",
                    phase=status["phase"], error=status["last_error"],
                )
                _print({"error": f"stop verification failed: {status['last_error']}"})
                return 1
            auditor.emit("stop_model", model=model, result="ok")
            journal.append("ModelStopRequested", model_id=model, result="ok")
            _print(_lifecycle_payload({"model": model}, auditor, journal))
            return 0
        if command == "switch":
            model = supervisor.switch_model(args.to, request_id=args.request_id)
            auditor.emit("switch_model", model=model, result="ok")
            journal.append("ModelStopRequested", model_id=args.to, result="ok")
            journal.append("ModelStartRequested", model_id=model, result="ok")
            _print(_lifecycle_payload({"model": model}, auditor, journal))
            return 0
        if command == "recover":
            result = supervisor.recover()
            auditor.emit(
                "recover",
                result="ok",
                recovered_leases=result["recovered_leases"],
                orphan_units=result["orphan_units"],
                state_restored=result["state_restored"],
            )
            if result.get("quarantined"):
                journal.append(
                    "RecoveryBlocked", model_id=result["quarantined"][0], result="quarantined"
                )
            _print(_lifecycle_payload(result, auditor, journal))
            return 0
        if command == "audit":
            events = auditor.events()
            if args.tail is not None:
                events = events[-args.tail :]
            _print({"events": events, **auditor.gaps_snapshot()})
            return 0
    except (SupervisorError, TransitionDenied, InvalidTransition, LeaseDenied, DrainTimeout) as exc:
        auditor.emit(f"{command}_denied", result="denied", error=str(exc))
        _print(_lifecycle_payload({"error": str(exc)}, auditor, journal))
        return 1
    return 2


def _verify_cache_from_args(args: Any) -> int:
    """CLI adapter for the verification cache: gather facts, record or check.

    Fact gathering (git SHA, lock/config/input hashes, env fingerprint, tool
    versions) lives at the interface boundary; the domain service stays pure.
    """
    import hashlib
    import os
    import platform
    import subprocess

    from optimizer_platform.modules.operations.verification_cache import (
        CacheKey,
        CorruptionError,
        FileCacheStore,
        VerificationCacheService,
    )

    repo: Path = args.repo.resolve()

    def _file_sha(path: Path) -> str:
        return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else "absent"

    git_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    selection = sorted(args.selection)
    input_hashes = hashlib.sha256(
        "\n".join(f"{p}:{_file_sha(repo / p)}" for p in selection).encode()
    ).hexdigest()
    env_fp = ";".join(
        f"{k}={os.environ.get(k, '')}"
        for k in ("CUDA_VISIBLE_DEVICES", "HF_HUB_OFFLINE", "OMP_NUM_THREADS")
    )
    tools = []
    for tool in ("pytest", "ruff", "mypy"):
        try:
            out = subprocess.run(
                [tool, "--version"], capture_output=True, text=True, check=True
            ).stdout
            tools.append(f"{tool}={out.strip().splitlines()[0][:60]}")
        except (OSError, subprocess.SubprocessError):
            tools.append(f"{tool}=unknown")
    key = CacheKey(
        git_sha=git_sha,
        lock_sha256=_file_sha(repo / "uv.lock"),
        python_version=platform.python_version(),
        tool_versions=";".join(tools),
        test_selection="|".join(selection),
        test_config_sha256=_file_sha(repo / "pyproject.toml"),
        env_fingerprint=env_fp,
        scanner_config_sha256="none",
        input_file_hashes=input_hashes,
    )
    cache_dir: Path = args.cache_dir or (repo / "var" / "cache" / "verify")
    service = VerificationCacheService(FileCacheStore(cache_dir))
    if args.vc_command == "record":
        service.record(key, args.status)
        print(f"recorded {args.status} key={key.fingerprint()[:12]}")
        return 0
    try:
        entry = service.check(key, expect=args.expect)
    except CorruptionError:
        print("CORRUPT cache envelope rejected")
        return 2
    if entry is None:
        print("MISS/STALE")
        return 1
    print(service.explain_hit(entry))
    return 0


def _select_tests_from_args(args: Any) -> int:
    """CLI adapter for incremental selection: graph → selection → policy → evidence."""
    import hashlib
    import json

    from optimizer_platform.modules.operations.test_selection import (
        GraphError,
        apply_policy,
        build_graph,
        select_for_changes,
    )

    repo: Path = args.repo.resolve()
    try:
        graph = build_graph(repo)
    except GraphError as exc:
        print(f"fail-closed: {exc}")
        return 2
    selection = apply_policy(graph, select_for_changes(graph, args.changed), args.changed)
    fingerprint = hashlib.sha256(
        json.dumps(selection.tests, sort_keys=True).encode()
    ).hexdigest()
    print(f"level={selection.level} escalated={selection.escalated} tests={len(selection.tests)}")
    print(f"reason: {selection.reason}")
    if args.evidence:
        args.evidence.write_text(
            json.dumps(
                {
                    "changed": args.changed,
                    "tests": selection.tests,
                    "level": selection.level,
                    "escalated": selection.escalated,
                    "reason": selection.reason,
                    "selection_fingerprint": fingerprint,
                },
                indent=2,
            )
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "benchmark":
        from optimizer_platform.interfaces.cli.benchmarks import handle

        code, payload = handle(args)
        _print(payload)
        return code
    if args.command == "fake-run":
        baseline = HarnessVersion(model_ref="fake-baseline", prompt_ref="p1")
        candidate = HarnessVersion(model_ref="fake-candidate", prompt_ref="p2")
        result = run_fake_experiment(
            baseline=baseline,
            candidate=candidate,
            budget_limit=args.budget,
            policy=GatePolicy(quality_floor=args.floor),
            baseline_quality=args.baseline_quality,
            candidate_quality=args.candidate_quality,
        )
        _print(
            {
                "gate": result.gate.status.value,
                "reasons": list(result.gate.reasons),
                "promoted": result.promoted_hash,
                "rolled_back_to": result.rolled_back_to,
                "generation": result.deployment.generation,
            }
        )
        return 0 if result.gate.status.value == "PASS" else 1
    if args.command == "fake-demo":
        code, payload = _fake_demo(args.db)
        _print(payload)
        return code

    if args.command == "model-server":
        if args.server_command == "ensure":
            return _ensure_model_server(args.config)
        return _watch(args)

    if args.command == "integrations":
        from optimizer_platform.integrations.registry import integration_status

        _print(integration_status())
        return 0

    if args.command == "acceptance":
        from optimizer_platform.interfaces.cli.acceptance_status import (
            acceptance_status,
        )

        if args.acceptance_command == "status":
            try:
                _print(acceptance_status())
            except (OSError, ValueError) as exc:
                _print({"error": str(exc)})
                return 1
            return 0
        # status-v2: explicit ledger first; never hide an explicit-path failure.
        from optimizer_platform.interfaces.cli.acceptance_status_v2 import (
            acceptance_status_v2,
        )

        try:
            payload = acceptance_status_v2(args.ledger)
        except (OSError, ValueError) as exc:
            _print({"error": str(exc)})
            return 1
        _print(payload)
        # Display success (0) is separate from release eligibility: strict inspection
        # returns non-zero while any required condition is unmet.
        if args.strict and not payload["release_eligible"]:
            return 1
        return 0

    if args.command == "runtime":
        return _runtime(args)
    if args.command == "verify-cache":
        return _verify_cache_from_args(args)
    if args.command == "select-tests":
        return _select_tests_from_args(args)

    args.db.parent.mkdir(parents=True, exist_ok=True)
    store = SqliteStore(args.db)
    try:
        if args.command == "experiment":
            if args.exp_command == "create":
                _create_from_args(store, args)
                _print({"created": args.id})
                return 0
            if args.exp_command == "run":
                payload = _run(store, args.id, args.model_server, args.runtime_config)
                _print(payload)
                return 0 if payload["gate"] == "PASS" else 1
            if args.exp_command == "status":
                spec = store.get_experiment(args.id)
                if spec is None:
                    _print({"error": "unknown experiment"})
                    return 1
                _print(
                    {
                        "experiment": spec,
                        "trials": store.list_trials(args.id),
                        "budget": store.budget_snapshot(args.id),
                    }
                )
                return 0
        if args.command == "deployment":
            if args.dep_command == "promote":
                deployment = store.load_deployment()
                generation = (
                    args.generation
                    if args.generation is not None
                    else deployment.generation
                )
                updated = store.promote(
                    args.hash, args.evaluated or args.hash, generation
                )
                _print(
                    {
                        "active": updated.active_hash,
                        "previous": updated.previous_hash,
                        "generation": updated.generation,
                    }
                )
                return 0
            if args.dep_command == "rollback":
                updated = store.rollback()
                _print(
                    {
                        "active": updated.active_hash,
                        "previous": updated.previous_hash,
                        "generation": updated.generation,
                    }
                )
                return 0
            if args.dep_command == "status":
                deployment = store.load_deployment()
                _print(
                    {
                        "active": deployment.active_hash,
                        "previous": deployment.previous_hash,
                        "generation": deployment.generation,
                        "history": store.list_promotions(),
                    }
                )
                return 0
        if args.command == "evaluation" and args.ev_command == "compare":
            spec = store.get_experiment(args.id)
            if spec is None:
                _print({"error": "unknown experiment"})
                return 1
            runner = build_experiment_runner(store, args.id)
            side_baseline = runner._candidate(spec, "baseline")
            side_candidate = runner._candidate(spec, "candidate")
            report = runner._evaluate_without_call(spec, side_baseline, side_candidate)
            _print(
                {
                    "experiment_id": args.id,
                    "baseline_hash": spec["baseline_hash"],
                    "candidate_hash": spec["candidate_hash"],
                    "gate": report.gate_status,
                    "reasons": list(report.reasons),
                    "confidence_bound": report.confidence_bound,
                    "baseline_cost_per_success": report.baseline_cost_per_success,
                    "candidate_cost_per_success": report.candidate_cost_per_success,
                }
            )
            return 0
        if args.command == "candidate" and args.cand_command == "show":
            record = store.get_candidate(args.hash)
            if record is None:
                _print({"error": "unknown candidate"})
                return 1
            _print(record)
            return 0
        return 2
    except Exception as exc:  # noqa: BLE001
        _print({"error": str(exc)})
        return 1
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
