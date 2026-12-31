"""stdio MCP server exposing the adaptive executor (mission §3/§5).

Official extension surfaces: ``codex mcp add <name> -- <cmd>`` and
OpenCode ``mcp.servers`` both speak MCP over stdio.  This server offers:

- ``adaptive_execute``: one structured argv command (never a raw shell
  string) through the direct backend, with correlation ID + telemetry
- ``adaptive_batch``: a dependency-ordered task list through the
  scheduler (bounded concurrency, serialized writers)

JSON-RPC 2.0, one message per line.  Responses embed ``correlation_id``
so a consumer transcript can be joined with the telemetry sink.
"""
from __future__ import annotations

import json
import math
import os
import sys
import time
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from optimizer_platform.integrations.executors.adaptive_executor import (
    AdaptiveExecutor,
    AdaptiveTask,
    ExecutorPolicy,
)
from optimizer_platform.integrations.executors.telemetry import (
    TelemetryRecord,
    TelemetrySink,
    command_fingerprint,
    new_trace_ids,
)

PROTOCOL_VERSION = "2024-11-05"
SUPPORTED_PROTOCOL_VERSIONS = frozenset(
    {"2024-11-05", "2025-03-26", "2025-06-18"}
)
SERVER_INFO = {"name": "adaptive-executor", "version": "0.1.0"}

_TOOLS = (
    {
        "name": "adaptive_execute",
        "description": (
            "Run one structured argv command (no shell string) through the "
            "adaptive executor; returns exit code, output and telemetry."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "argv vector; never reinterpreted as shell",
                },
                "cwd": {"type": "string"},
                "timeout_seconds": {"type": "number"},
            },
            "required": ["command", "cwd"],
        },
    },
    {
        "name": "adaptive_batch",
        "description": (
            "Run a dependency-ordered batch of argv commands through the "
            "bounded scheduler (CPU concurrency <= 8, writers serialized)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "tasks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "command": {"type": "array", "items": {"type": "string"}},
                            "depends_on": {"type": "array", "items": {"type": "string"}},
                            "writer": {"type": "boolean"},
                        },
                        "required": ["id", "command"],
                    },
                },
                "cwd": {"type": "string"},
                "max_concurrency": {"type": "integer"},
            },
            "required": ["tasks", "cwd"],
        },
    },
)


def _check_cwd(cwd: str) -> None:
    """R03 mitigation: when ADAPTIVE_EXECUTOR_ALLOWED_ROOTS is set (os path
    separator separated), every cwd must resolve inside one of those roots.
    Unset keeps the local-harness default (permissive) — documented."""
    roots_raw = os.environ.get("ADAPTIVE_EXECUTOR_ALLOWED_ROOTS", "")
    if not Path(cwd).is_dir():
        raise ValueError("cwd must be an existing directory")
    if not roots_raw:
        return
    roots = [Path(part).resolve() for part in roots_raw.split(os.pathsep) if part]
    resolved = Path(cwd).resolve()
    if not any(resolved == root or root in resolved.parents for root in roots):
        raise PermissionError(
            f"cwd {cwd!r} is outside ADAPTIVE_EXECUTOR_ALLOWED_ROOTS"
        )


def _result_text(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]


def handle_message(
    message: Mapping[str, Any],
    *,
    executor: AdaptiveExecutor,
    sink: TelemetrySink,
) -> dict[str, Any] | None:
    msg_id = message.get("id")
    method = message.get("method")
    # R09: a JSON-RPC notification carries no id and must never receive a
    # response — this covers notifications/initialized AND notifications/cancelled
    if msg_id is None and method is not None and str(method).startswith("notifications/"):
        return None
    if method == "initialize":
        params = message.get("params") or {}
        requested = params.get("protocolVersion")
        negotiated = (
            requested
            if requested in SUPPORTED_PROTOCOL_VERSIONS
            else PROTOCOL_VERSION
        )
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": negotiated,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": list(_TOOLS)}}
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        correlation_id = uuid.uuid4().hex
        trace_id, span_id = new_trace_ids()
        started_at = time.time()
        started = time.monotonic()
        try:
            if name == "adaptive_execute":
                payload = _call_execute(executor, arguments, correlation_id)
            elif name == "adaptive_batch":
                payload = _call_batch(executor, arguments, correlation_id)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": f"unknown tool: {name}"},
                }
        except (ValueError, TypeError, PermissionError) as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32602, "message": str(exc)},
            }
        payload["correlation_id"] = correlation_id
        payload["trace_id"] = trace_id
        sink.emit(
            TelemetryRecord(
                correlation_id=correlation_id,
                consumer="mcp",
                backend=payload.get("backend", "direct"),
                wall_ms=round((time.monotonic() - started) * 1000, 3),
                success=bool(payload.get("success")),
                output_bytes=int(payload.get("output_bytes", 0)),
                task_id=str(name),
                command_sha256=command_fingerprint(arguments.get("command")),
                exit_code=payload.get("returncode"),
                started_at=started_at,
                ended_at=time.time(),
                event="execution" if name == "adaptive_execute" else "batch",
                trace_id=trace_id,
                span_id=span_id,
            )
        )
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {"content": _result_text(payload), "isError": False},
        }
    if msg_id is not None:
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"method not found: {method}"},
        }
    return None


def _call_execute(
    executor: AdaptiveExecutor, arguments: Mapping[str, Any], correlation_id: str
) -> dict[str, Any]:
    if "command" not in arguments:
        raise ValueError("adaptive_execute requires 'command' (argv array)")
    command = arguments["command"]
    if isinstance(command, str):
        raise TypeError("adaptive_execute requires an argv array, not a shell string")
    task_timeout = None
    if "timeout_seconds" in arguments:
        raw_timeout = arguments["timeout_seconds"]
        if isinstance(raw_timeout, bool) or not isinstance(raw_timeout, (int, float)):
            # Fixed message: the raw value must never be echoed into the error.
            raise ValueError("adaptive_execute 'timeout_seconds' must be a positive finite number")
        try:
            task_timeout = float(raw_timeout)
        except OverflowError:
            raise ValueError("adaptive_execute 'timeout_seconds' must be a positive finite number") from None
        if not math.isfinite(task_timeout) or task_timeout <= 0 or task_timeout > 86400:
            # Upper bound 24h: CPython subprocess poll timeouts overflow in ms on
            # some runtimes; agent tasks should not need longer.
            raise ValueError("adaptive_execute 'timeout_seconds' must be in (0, 86400]")
    if "cwd" not in arguments:
        raise ValueError("adaptive_execute requires 'cwd'")
    cwd = str(arguments["cwd"])
    _check_cwd(cwd)
    report = executor.run(
        [
            AdaptiveTask(
                id=correlation_id,
                command=tuple(command),
                timeout_seconds=task_timeout,
            )
        ],
        cwd=cwd,
    )
    outcome = report.outcomes.get(correlation_id, {})
    stdout = str(outcome.get("stdout", ""))
    stderr = str(outcome.get("stderr", ""))
    return {
        "backend": "direct",
        "success": outcome.get("returncode") == 0,
        "returncode": outcome.get("returncode"),
        "timed_out": bool(outcome.get("timed_out")),
        "stdout": stdout,
        "stderr": stderr,
        "output_bytes": len(stdout.encode()) + len(stderr.encode()),
        "status": report.statuses.get(correlation_id),
    }


def _call_batch(
    executor: AdaptiveExecutor, arguments: Mapping[str, Any], correlation_id: str
) -> dict[str, Any]:
    if "tasks" not in arguments:
        raise ValueError("adaptive_batch requires 'tasks' (non-empty array)")
    raw_tasks = arguments["tasks"]
    if not isinstance(raw_tasks, Sequence) or not raw_tasks:
        raise ValueError("adaptive_batch requires a non-empty tasks array")
    tasks = []
    for index, raw in enumerate(raw_tasks):
        if not isinstance(raw, Mapping):
            raise TypeError(f"adaptive_batch tasks[{index}] must be an object")
        for field in ("id", "command"):
            if field not in raw:
                raise ValueError(f"adaptive_batch tasks[{index}] requires '{field}'")
        if isinstance(raw["command"], str) or not isinstance(raw["command"], (list, tuple)) or not raw["command"]:
            raise TypeError("batch task commands must be non-empty argv arrays")
        if not all(isinstance(part, str) for part in raw["command"]):
            raise TypeError("batch task commands must contain only string argv elements")
        if not isinstance(raw["id"], str) or not raw["id"]:
            raise ValueError(f"adaptive_batch tasks[{index}] requires a non-empty string 'id'")
        if not isinstance(raw.get("depends_on", ()), (list, tuple)):
            raise TypeError(f"adaptive_batch tasks[{index}] 'depends_on' must be an array of strings")
        if not all(isinstance(dep, str) for dep in raw.get("depends_on", ())):
            raise TypeError(f"adaptive_batch tasks[{index}] 'depends_on' must be an array of strings")
        writer_flag = raw.get("writer", False)
        if not isinstance(writer_flag, bool):
            raise TypeError(f"adaptive_batch tasks[{index}] 'writer' must be a boolean")
        tasks.append(
            AdaptiveTask(
                id=raw["id"],
                command=tuple(raw["command"]),
                depends_on=tuple(raw.get("depends_on", ())),
                writer=writer_flag,
            )
        )
    policy = executor.policy
    max_concurrency = arguments.get("max_concurrency", policy.max_concurrency)
    if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
        raise ValueError("'max_concurrency' must be an integer >= 1")
    if "cwd" not in arguments:
        raise ValueError("adaptive_batch requires 'cwd'")
    cwd = str(arguments["cwd"])
    _check_cwd(cwd)
    batch_executor = AdaptiveExecutor(
        policy=ExecutorPolicy(max_concurrency=max_concurrency), trace=executor.trace
    )
    report = batch_executor.run(tasks, cwd=cwd)
    return {
        "backend": "scheduler",
        "success": report.all_succeeded,
        "statuses": report.statuses,
        "order": report.order,
        "output_bytes": sum(
            len(str(o.get("stdout", ""))) + len(str(o.get("stderr", "")))
            for o in report.outcomes.values()
        ),
    }


def main(stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    inp = stdin or sys.stdin
    out = stdout or sys.stdout
    executor = AdaptiveExecutor(policy=ExecutorPolicy(max_concurrency=8), trace=True)
    sink = TelemetrySink()
    for line in inp:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            out.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "parse error"},
                    }
                )
                + "\n"
            )
            out.flush()
            continue
        if not isinstance(message, dict):
            out.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "invalid request"},
                    }
                )
                + "\n"
            )
            out.flush()
            continue
        try:
            response = handle_message(message, executor=executor, sink=sink)
        except Exception as exc:  # noqa: BLE001 - one bad message must not kill the server
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {"code": -32603, "message": f"internal error: {exc}"},
            }
        if response is not None:
            out.write(json.dumps(response, ensure_ascii=False) + "\n")
            out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())