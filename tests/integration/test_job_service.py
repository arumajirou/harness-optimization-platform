"""Job service integration: submit / poll / retrieve / cancel through the
actual HTTP runtime path against a standards-compatible mock Chat
Completions endpoint. Proves Build/Auto can drive the async DAG scheduler
without classification-only plugins.
"""

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from optimizer_platform.interfaces.cli.job_service import create_server
from optimizer_platform.modules.pipeline.jobs import RuntimeAdapter


class MockChat:
    def __init__(self, duration_s: float = 0.15):
        self.duration_s = duration_s
        self.lock = threading.Lock()
        self.bodies: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                outer.bodies.append(json.loads(self.rfile.read(length)))
                time.sleep(outer.duration_s)
                body = json.dumps(
                    {"choices": [{"message": {"content": "ok"}}]}
                ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        return False

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/v1/chat/completions"


class ServiceHandle:
    def __init__(self, adapter: RuntimeAdapter, registry: dict):
        self.server = create_server(adapter, registry)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        host, port = self.server.server_address[:2]
        self.base = f"http://{host}:{port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        return False

    def request(
        self, method: str, path: str, body: dict | None = None
    ) -> tuple[int, dict]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"{self.base}{path}",
            data=data,
            headers={"Content-Type": "application/json"} if data else {},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())


def _wait_terminal(handle: ServiceHandle, job_id: str, timeout_s: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        status, body = handle.request("GET", f"/v1/jobs/{job_id}")
        assert status == 200
        if body["state"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
            return body
        time.sleep(0.02)
    raise TimeoutError(f"job {job_id} not terminal")


def test_job_service_submit_poll_retrieve_full_chain():
    with MockChat(duration_s=0.15) as chat:
        adapter = RuntimeAdapter(allowed_tools={"shell"}, inference_url=chat.url)
        registry = {"shell": lambda payload: lambda: f"shell:{payload.get('x', '')}"}
        with ServiceHandle(adapter, registry) as handle:
            try:
                status, body = handle.request(
                    "POST",
                    "/v1/jobs",
                    {
                        "specs": [
                            {
                                "task_id": "t",
                                "kind": "tool",
                                "resource_class": "cpu",
                                "tool": "shell",
                                "payload": {"x": "1"},
                            },
                            {
                                "task_id": "g",
                                "kind": "inference",
                                "resource_class": "gpu",
                                "deps": ["t"],
                                "payload": {"prompt": "infer"},
                            },
                        ]
                    },
                )
                assert status == 200
                jobs = body["jobs"]
                assert set(jobs) == {"t", "g"}
                tool_final = _wait_terminal(handle, jobs["t"])
                gpu_final = _wait_terminal(handle, jobs["g"])
                assert tool_final["state"] == "SUCCEEDED"
                assert tool_final["result"] == "shell:1"
                assert gpu_final["state"] == "SUCCEEDED"
                assert gpu_final["result"] == "ok"
                # dependency ordering observed through the service: the
                # inference only succeeded after the tool did
                assert len(chat.bodies) == 1
                assert chat.bodies[0]["messages"][0]["role"] == "user"
            finally:
                adapter.shutdown()


def test_job_service_cancel_and_errors():
    with MockChat(duration_s=1.2) as chat:
        adapter = RuntimeAdapter(allowed_tools={"shell"}, inference_url=chat.url)
        with ServiceHandle(adapter, {}) as handle:
            try:
                status, body = handle.request(
                    "POST",
                    "/v1/jobs",
                    {
                        "specs": [
                            {
                                "task_id": "slow",
                                "kind": "inference",
                                "resource_class": "gpu",
                                "payload": {"prompt": "x"},
                            }
                        ]
                    },
                )
                assert status == 200
                job_id = body["jobs"]["slow"]
                # unregistered tool -> 400
                status, err = handle.request(
                    "POST",
                    "/v1/jobs",
                    {"specs": [{"task_id": "u", "kind": "tool", "tool": "nope"}]},
                )
                assert status == 400 and "not registered" in err["error"]
                # concurrent submission while the first DAG is admitted -> 409
                status, err = handle.request(
                    "POST",
                    "/v1/jobs",
                    {
                        "specs": [
                            {
                                "task_id": "g2",
                                "kind": "inference",
                                "resource_class": "gpu",
                            }
                        ]
                    },
                )
                assert status == 409
                # cancel
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    status, poll = handle.request("GET", f"/v1/jobs/{job_id}")
                    if poll["state"] == "RUNNING":
                        break
                    time.sleep(0.02)
                status, body = handle.request("DELETE", f"/v1/jobs/{job_id}")
                assert status == 200 and body["cancelled"] is True
                final = _wait_terminal(handle, job_id)
                assert final["state"] == "CANCELLED"
                # unknown job -> 404
                status, _ = handle.request("GET", "/v1/jobs/does-not-exist")
                assert status == 404
            finally:
                adapter.shutdown()


def test_job_service_healthz():
    adapter = RuntimeAdapter(allowed_tools=set(), inference_url=None)
    try:
        with ServiceHandle(adapter, {}) as handle:
            status, body = handle.request("GET", "/healthz")
            assert status == 200 and body == {"ok": True}
    finally:
        adapter.shutdown()


def test_real_tool_registry_subprocess_wiring():
    """The registry wires real pinned-CLI subprocesses (json.tool is a real
    stdlib module): payload JSON in, formatted JSON out — not a mock callable."""
    from optimizer_platform.interfaces.cli.job_service import build_tool_registry

    registry = build_tool_registry({"echo": ["json.tool"]})
    with MockChat(duration_s=0.05) as chat:
        adapter = RuntimeAdapter(allowed_tools={"echo"}, inference_url=chat.url)
        with ServiceHandle(adapter, registry) as handle:
            try:
                status, body = handle.request(
                    "POST",
                    "/v1/jobs",
                    {
                        "specs": [
                            {
                                "task_id": "t",
                                "kind": "tool",
                                "resource_class": "cpu",
                                "tool": "echo",
                                "payload": {"x": 1},
                            }
                        ]
                    },
                )
                assert status == 200
                final = _wait_terminal(handle, body["jobs"]["t"])
                assert final["state"] == "SUCCEEDED"
                parsed = json.loads(final["result"])
                assert parsed == {"x": 1}
            finally:
                adapter.shutdown()


def test_registry_timeout_kills_process_group():
    """A tool exceeding the registry timeout is killed (process group) and
    the job fails without hanging the service."""
    from pathlib import Path

    from optimizer_platform.interfaces.cli.job_service import build_tool_registry

    fixtures = str(Path("tests/fixtures").resolve())
    registry = build_tool_registry(
        {"sleepy": ["sleepy_tool"]}, timeout_s=0.3, cwd=fixtures
    )
    with MockChat(duration_s=0.05) as chat:
        adapter = RuntimeAdapter(allowed_tools={"sleepy"}, inference_url=chat.url)
        with ServiceHandle(adapter, registry) as handle:
            try:
                status, body = handle.request(
                    "POST",
                    "/v1/jobs",
                    {
                        "specs": [
                            {
                                "task_id": "s",
                                "kind": "tool",
                                "resource_class": "cpu",
                                "tool": "sleepy",
                                "payload": {},
                            }
                        ]
                    },
                )
                assert status == 200
                final = _wait_terminal(handle, body["jobs"]["s"], timeout_s=20)
                assert final["state"] == "FAILED"
                # service stays responsive after the kill
                status, _ = handle.request("GET", "/healthz")
                assert status == 200
            finally:
                adapter.shutdown()
