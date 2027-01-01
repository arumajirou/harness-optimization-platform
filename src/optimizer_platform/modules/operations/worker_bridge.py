"""F06: real Supervisor startup path — build real worker adapters from a
manifest/CLI and execute them through the existing AHE assets
(WorkerSupervisor, CheckpointStore, IndependentVerifier).

A lambda injected directly into a test never counts as adapter integration:
this bridge constructs H5CompatibleWorkerAdapter instances over real
subprocess runners and routes every execution through AHE WorkerSupervisor
(idempotent effect receipts) so duplicate notifications replay instead of
re-executing.
"""
from __future__ import annotations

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

_AHE_DEFAULT_SRC = "/home/az/repo-check/agent_harness_engineering/src"


def ahe_src() -> Path:
    return Path(os.environ.get("AHE_SRC", _AHE_DEFAULT_SRC))


def import_ahe_v3() -> dict[str, Any]:
    src = str(ahe_src())
    if src not in sys.path:
        sys.path.insert(0, src)
    from agent_harness.v3 import checkpoint as ahe_checkpoint  # type: ignore[import-not-found]
    from agent_harness.v3 import verifier as ahe_verifier  # type: ignore[import-not-found]
    from agent_harness.v3 import worker_adapter as ahe_worker  # type: ignore[import-not-found]
    return {"checkpoint": ahe_checkpoint, "verifier": ahe_verifier, "worker": ahe_worker}


def argv_runner(argv: list[str], *, timeout: int = 60) -> Callable[[Any], dict[str, Any]]:
    """Real subprocess runner for H5CompatibleWorkerAdapter."""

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
    """Execute one task through AHE WorkerSupervisor + CheckpointStore.

    Returns the platform WorkerResponse mapped from the AHE observation.
    AHE receipts make duplicate execution idempotent (replay, not re-run).
    """
    worker_mod = bridge["worker"]
    adapter = worker_mod.H5CompatibleWorkerAdapter(
        argv_runner(task.argv), worker_revision="v4-f06")
    request = worker_mod.WorkerRequest(
        run_id=run_id, task_id=task.task_id, prompt=f"execute {task.task_id}",
        workspace_dir=str(workspace), model_route=model_route, timeout_seconds=60)
    observation = bridge["supervisor"].run(adapter, request)
    return WorkerResponse(
        run_id=run_id, session_id=task.task_id,
        model_id=model_route, provider_id="ahe-h5",
        finish_reason="STOP_COMPLETE" if observation.exit_code == 0 else "STOP_ERROR",
        exit_code=observation.exit_code, tool_status="NONE",
        context_compaction=False,
        usage={"latency": observation.latency_seconds})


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