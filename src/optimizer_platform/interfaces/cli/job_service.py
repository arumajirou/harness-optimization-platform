"""HTTP Job service: exposes the async Job API (submit / poll / retrieve /
cancel) over HTTP so Build/Auto runtimes reach the asynchronous DAG scheduler
through the actual runtime path instead of classification-only plugins.

Stdlib only. Tool callables come from an injected registry — the service never
spawns host Python on its own. Deterministic shutdown: SIGTERM/SIGINT stop the
server, then the adapter (GPU lease drain/quarantine included).

Endpoints:
  POST   /v1/jobs          {"specs": [...]}      -> {"jobs": {task_id: job_id}}
  GET    /v1/jobs/<id>                            -> {"state", "result?", "error?"}
  DELETE /v1/jobs/<id>                            -> {"cancelled": bool}
  GET    /healthz                                 -> {"ok": true}
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TextIO

from optimizer_platform.modules.pipeline.execution import ExecutionRefused
from optimizer_platform.modules.pipeline.jobs import (
    DagAdmissionError,
    JobSpec,
    RuntimeAdapter,
)

SRC_ROOT = str(Path(__file__).resolve().parents[3])


def build_tool_registry(
    registrations: dict[str, list[str]],
    python: str | None = None,
    timeout_s: float = 30.0,
    cwd: str | None = None,
) -> dict[str, Callable]:
    """Real authorized tool registry: each registered tool becomes a pinned
    CLI subprocess factory (payload JSON on stdin, bounded stdout, process
    group timeout kill — the same execution contract as BoundedExecution).

    Fail-closed: tools not registered here are refused with 400 by the
    service; the scheduler's allowed-set check applies on top.
    """
    interpreter = python or sys.executable
    workdir = cwd or SRC_ROOT

    def factory(module_args: list[str]) -> Callable:
        def make(payload: dict) -> Callable[[], object]:
            def call() -> object:
                proc = subprocess.Popen(
                    [interpreter, "-m", *module_args],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    cwd=workdir,
                    start_new_session=True,
                    env={
                        "PATH": os.environ.get("PATH", ""),
                        "PYTHONPATH": workdir,
                        "PYTHONSAFEPATH": "1",
                    },
                )
                try:
                    out, _ = proc.communicate(
                        json.dumps(payload).encode(), timeout=timeout_s
                    )
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()
                    raise RuntimeError(f"tool timed out after {timeout_s}s")
                if proc.returncode != 0:
                    raise RuntimeError(f"tool exited with {proc.returncode}")
                return out.decode("utf-8", "replace")[:65536]

            return call

        return make

    return {name: factory(args) for name, args in registrations.items()}


class JobService:
    """Wraps a RuntimeAdapter with an injected tool registry.

    Registry entries are factories ``payload -> zero-arg callable``: the
    scheduler invokes tool callables without arguments (BoundedExecution
    contract), so the service binds the request payload at submit time.
    """

    def __init__(self, adapter: RuntimeAdapter, tool_registry: dict[str, Callable]):
        self.adapter = adapter
        self.tool_registry = tool_registry

    def specs_from_payload(self, payload: dict) -> list[JobSpec]:
        specs: list[JobSpec] = []
        for item in payload.get("specs", []):
            task_id = str(item["task_id"])
            kind = str(item.get("kind", "tool"))
            tool = item.get("tool")
            fn: Callable | None = None
            if kind == "tool":
                if tool not in self.tool_registry:
                    raise ValueError(
                        f"tool {tool!r} is not registered with this service"
                    )
                fn = self.tool_registry[tool](dict(item.get("payload", {})))
            specs.append(
                JobSpec(
                    task_id=task_id,
                    deps=tuple(str(dep) for dep in item.get("deps", [])),
                    kind=kind,
                    resource_class=str(item.get("resource_class", "cpu")),
                    tool=tool,
                    fn=fn,
                    payload=dict(item.get("payload", {})),
                )
            )
        return specs


class JobServiceHandler(BaseHTTPRequestHandler):
    service: JobService  # bound by create_server

    def _send(self, status: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send(200, {"ok": True})
            return
        if self.path.startswith("/v1/jobs/"):
            job_id = self.path[len("/v1/jobs/") :]
            try:
                state, result, error = self.service.adapter.job_snapshot(job_id)
            except KeyError:
                self._send(404, {"error": "unknown job"})
                return
            body: dict = {"state": state}
            if state == "SUCCEEDED":
                body["result"] = result
            if error:
                body["error"] = error
            self._send(200, body)
            return
        self._send(404, {"error": "not found"})

    def do_DELETE(self) -> None:
        if not self.path.startswith("/v1/jobs/"):
            self._send(404, {"error": "not found"})
            return
        job_id = self.path[len("/v1/jobs/") :]
        try:
            cancelled = self.service.adapter.cancel(job_id)
        except KeyError:
            self._send(404, {"error": "unknown job"})
            return
        self._send(200, {"cancelled": cancelled})

    def do_POST(self) -> None:
        if self.path != "/v1/jobs":
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", 0))
        try:
            payload = json.loads(self.rfile.read(length))
        except json.JSONDecodeError:
            self._send(400, {"error": "body must be JSON"})
            return
        try:
            specs = self.service.specs_from_payload(payload)
            job_ids = self.service.adapter.submit_dag(specs)
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
        except ExecutionRefused as exc:
            self._send(403, {"error": str(exc)})
        except DagAdmissionError as exc:
            self._send(409, {"error": str(exc)})
        else:
            self._send(200, {"jobs": job_ids})

    def log_message(self, *args) -> None:
        pass


def create_server(
    adapter: RuntimeAdapter,
    tool_registry: dict[str, Callable],
    host: str = "127.0.0.1",
    port: int = 0,
) -> ThreadingHTTPServer:
    handler = type(
        "BoundJobServiceHandler",
        (JobServiceHandler,),
        {"service": JobService(adapter, tool_registry)},
    )
    return ThreadingHTTPServer((host, port), handler)


def main(argv: list[str] | None = None, out: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Async pipeline Job service (issue #53)"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--inference-url", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument(
        "--allowed-tools", default="", help="comma-separated allowed tool names"
    )
    parser.add_argument(
        "--register-tool",
        action="append",
        default=[],
        metavar="NAME=MODULE",
        help="register a real pinned-CLI tool (repeatable; module may carry args)",
    )
    parser.add_argument("--tool-timeout", type=float, default=30.0)
    args = parser.parse_args(argv)

    registrations: dict[str, list[str]] = {}
    for item in args.register_tool:
        name, _, module = item.partition("=")
        if name and module:
            registrations[name] = module.split()
    registry = build_tool_registry(registrations, timeout_s=args.tool_timeout)

    allowed = {name for name in args.allowed_tools.split(",") if name}
    adapter = RuntimeAdapter(
        allowed_tools=allowed,
        inference_url=args.inference_url,
        **({"model": args.model} if args.model else {}),
    )
    server = create_server(adapter, registry, host=args.host, port=args.port)
    host, port = server.server_address[:2]
    base_url = f"http://{host!s}:{int(port)}"
    print(
        json.dumps({"url": base_url, "status": "listening"}),
        file=out or sys.stdout,
        flush=True,
    )

    stopping = threading.Event()

    def stop(_signum, _frame) -> None:
        if stopping.is_set():
            return
        stopping.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        adapter.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
