"""Bounded native processes with durable, identity-checked execution state."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from optimizer_platform.contracts.benchmark import BenchmarkConfig


@dataclass(frozen=True)
class CommandStep:
    name: str
    argv: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ProcessOutcome:
    returncode: int
    timed_out: bool
    elapsed_seconds: float
    resumed: bool = False


def atomic_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".part")
    with temp.open("w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.flush()
        os.fsync(file.fileno())
    temp.replace(path)


def config_identity(config: BenchmarkConfig, steps: list[CommandStep]) -> str:
    files = {}
    for name in ("dataset", "samples", "prompt_template"):
        value = getattr(config, name)
        if value and Path(value).is_file():
            digest = hashlib.sha256()
            with Path(value).open("rb") as file:
                for block in iter(lambda: file.read(1024 * 1024), b""):
                    digest.update(block)
            files[name] = digest.hexdigest()
    payload = {
        "config": config.to_payload(),
        "steps": [asdict(s) for s in steps],
        "files": files,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def _stop_owned(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGINT)
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=3)
    except ProcessLookupError:
        process.wait()


def execute_steps(config: BenchmarkConfig, steps: list[CommandStep]) -> ProcessOutcome:
    config.validate()
    root = config.run_dir
    root.mkdir(parents=True, exist_ok=True)
    state_path = root / "process-state.json"
    identity = config_identity(config, steps)
    with (root / "run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("this benchmark run is already executing") from exc
        if state_path.exists():
            saved = json.loads(state_path.read_text())
            if saved.get("identity") != identity:
                raise ValueError("benchmark config or plan changed; use a new run_id")
            if saved.get("status") in {"RUNNING", "CANCELLED"}:
                raise ValueError(
                    "interrupted execution requires reconciliation; it is not retried"
                )
            return ProcessOutcome(
                saved["returncode"],
                saved["status"] == "TIMED_OUT",
                saved["elapsed_seconds"],
                True,
            )
        atomic_json(root / "config.json", config.to_payload())
        start = time.monotonic()
        deadline = start + config.timeout_seconds
        state = {
            "identity": identity,
            "status": "RUNNING",
            "steps": [],
            "started_at": time.time(),
        }
        atomic_json(state_path, state)
        code, timed_out = 0, False
        try:
            for index, step in enumerate(steps):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out, code = True, 124
                    break
                log = root / f"{index:02d}-{step.name}.log"
                record = {"name": step.name, "argv": list(step.argv), "log": str(log)}
                state["steps"].append(record)
                atomic_json(state_path, state)
                env = {**os.environ, **step.env}
                with log.open("wb") as output:
                    process = subprocess.Popen(
                        step.argv,
                        cwd=root,
                        env=env,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        start_new_session=True,
                    )
                    record["pid"] = process.pid
                    atomic_json(state_path, state)
                    try:
                        code = process.wait(timeout=remaining)
                    except subprocess.TimeoutExpired:
                        _stop_owned(process)
                        timed_out, code = True, 124
                    except BaseException:
                        _stop_owned(process)
                        raise
                record["returncode"] = code
                atomic_json(state_path, state)
                if code:
                    break
        except BaseException:
            state.update(
                status="CANCELLED",
                returncode=130,
                elapsed_seconds=time.monotonic() - start,
            )
            atomic_json(state_path, state)
            raise
        elapsed = time.monotonic() - start
        state.update(
            status="TIMED_OUT" if timed_out else "ERROR" if code else "COMPLETED",
            returncode=code,
            elapsed_seconds=elapsed,
        )
        atomic_json(state_path, state)
        return ProcessOutcome(code, timed_out, elapsed)
