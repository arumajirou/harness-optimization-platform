"""V5-05/V5-06: pinned-AHE worker bridge.

AHE is bound to a fixed revision (AHE_PINNED_REVISION) and a Manifest
contract.  No personal default path: AHE_SRC must be set explicitly and
its git HEAD must equal the pin (or AHE_REVISION must attest the pin when
no .git is present).  Missing AHE, revision mismatch, or API drift raises
AHEBlockedError (BLOCKED/FAILED) — never a pytest skip-as-success.
"""
from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from optimizer_platform.modules.operations.goal_run import WorkerResponse

AHE_PINNED_REVISION = "f61cb148fb4068677a16e45a973f29ce197d95ad"


class AHEBlockedError(RuntimeError):
    pass


def resolve_ahe_src() -> Path:
    src = os.environ.get("AHE_SRC")
    if not src:
        raise AHEBlockedError("AHE_SRC is not set; AHE integration is BLOCKED")
    return Path(src)


def verify_ahe_revision(src: Path) -> str:
    root = src.parent  # .../agent_harness_engineering
    git_dir = root / ".git"
    if git_dir.exists():
        try:
            head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                  capture_output=True, text=True, timeout=10, check=False).stdout.strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise AHEBlockedError(f"AHE revision probe failed: {exc}") from exc
        if head != AHE_PINNED_REVISION:
            raise AHEBlockedError(
                f"AHE revision mismatch: HEAD={head} pinned={AHE_PINNED_REVISION}")
        return head
    if os.environ.get("AHE_REVISION") != AHE_PINNED_REVISION:
        raise AHEBlockedError("AHE source has no .git and AHE_REVISION does not attest the pin")
    return AHE_PINNED_REVISION


def _check_api(mods: dict[str, Any]) -> None:
    worker, checkpoint, verifier = mods["worker"], mods["checkpoint"], mods["verifier"]
    required = [
        (worker, "H5CompatibleWorkerAdapter"), (worker, "WorkerRequest"),
        (worker, "WorkerSupervisor"), (checkpoint, "CheckpointStore"),
        (verifier, "IndependentVerifier"), (verifier, "VerificationRequest"),
    ]
    for mod, name in required:
        if not hasattr(mod, name):
            raise AHEBlockedError(f"AHE API drift: {name} missing from {mod.__name__}")
    if "worker_revision" not in inspect.signature(worker.H5CompatibleWorkerAdapter.__init__).parameters:
        raise AHEBlockedError("AHE API drift: H5CompatibleWorkerAdapter lacks worker_revision")
    if {"adapter", "request"} - set(inspect.signature(worker.WorkerSupervisor.run).parameters):
        raise AHEBlockedError("AHE API drift: WorkerSupervisor.run signature changed")


def import_ahe_v3() -> dict[str, Any]:
    src = resolve_ahe_src()
    verify_ahe_revision(src)
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    from agent_harness.v3 import checkpoint as ahe_checkpoint  # type: ignore[import-not-found]
    from agent_harness.v3 import verifier as ahe_verifier  # type: ignore[import-not-found]
    from agent_harness.v3 import worker_adapter as ahe_worker  # type: ignore[import-not-found]
    mods = {"checkpoint": ahe_checkpoint, "verifier": ahe_verifier, "worker": ahe_worker}
    _check_api(mods)
    return mods


def ahe_src() -> Path:  # backwards-compatible name; now fail-closed
    return resolve_ahe_src()


def argv_runner(argv: list[str], *, timeout: int = 60) -> Callable[[Any], dict[str, Any]]:
    def run(request: Any) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            proc = subprocess.run(argv, check=False, capture_output=True, text=True,
                                  timeout=timeout, cwd=str(Path(request.workspace_dir)))
            return {"final_result": proc.stdout.strip(), "exit_code": proc.returncode,
                    "stdout": proc.stdout, "stderr": proc.stderr,
                    "latency_seconds": time.perf_counter() - started,
                    "retries": 0, "tool_calls": [], "file_writes": [],
                    "artifacts": [], "metadata": {"argv": argv}}
        except subprocess.TimeoutExpired:
            return {"final_result": "", "exit_code": 124, "stdout": "", "stderr": "timeout",
                    "latency_seconds": timeout, "retries": 0, "tool_calls": [],
                    "file_writes": [], "artifacts": [], "metadata": {"argv": argv, "timeout": True}}
    return run


@dataclass
class BridgeTask:
    task_id: str
    argv: list[str]
    deps: tuple[str, ...] = ()


def execute_via_ahe(bridge: Any, task: BridgeTask, *, run_id: str,
                    workspace: Path, model_route: str = "local") -> WorkerResponse:
    worker_mod = bridge["worker"]
    adapter = worker_mod.H5CompatibleWorkerAdapter(
        argv_runner(task.argv), worker_revision=AHE_PINNED_REVISION)
    request = worker_mod.WorkerRequest(
        run_id=run_id, task_id=task.task_id, prompt=f"execute {task.task_id}",
        workspace_dir=str(workspace), model_route=model_route, timeout_seconds=60)
    observation = bridge["supervisor"].run(adapter, request)
    # IndependentVerifier: acceptance is its verdict, not mere existence.
    try:
        report = bridge["verifier"].IndependentVerifier().verify(
            bridge["verifier"].VerificationRequest(
                run_id=run_id, task_id=task.task_id, workspace_dir=str(workspace),
                observation=observation))
        verified = bool(report.passed)
    except Exception:  # noqa: BLE001 - verifier failure is fail-closed
        verified = False
    ok = observation.exit_code == 0 and verified
    return WorkerResponse(
        run_id=run_id, session_id=task.task_id,
        model_id=model_route, provider_id="ahe-h5",
        finish_reason="STOP_COMPLETE" if ok else "STOP_ERROR",
        exit_code=observation.exit_code if ok else 1, tool_status="NONE",
        context_compaction=False,
        usage={"latency": observation.latency_seconds, "independent_verified": verified})


def build_bridge(run_dir: Path) -> dict[str, Any]:
    mods = import_ahe_v3()
    store = mods["checkpoint"].CheckpointStore(run_dir / "ahe_effects.sqlite")
    return {**mods, "store": store,
            "supervisor": mods["worker"].WorkerSupervisor(store)}


def load_manifest(path: Path) -> list[BridgeTask]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    tasks = []
    for item in data["tasks"]:
        tasks.append(BridgeTask(task_id=str(item["task_id"]),
                                argv=[str(a) for a in item["argv"]],
                                deps=tuple(str(d) for d in item.get("deps", []))))
    return tasks
