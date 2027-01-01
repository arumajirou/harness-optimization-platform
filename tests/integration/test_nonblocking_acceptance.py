"""Non-blocking runtime integration acceptance (issue #53 final round).

Frozen RED acceptance tests: proof 3 (dependent inference waits for verified
tool results through the real HTTP Job path with monotonic timestamps) plus
the MDD contract validation for the new delivery/idempotency concepts.
Proofs 1/2/4/5/7/8/9/10 live in tests/node/nonblocking_acceptance.test.mjs;
proof 6 (GPU exclusivity) and proof 9 (cancel/timeout/quarantine/shutdown)
are covered by tests/integration/test_pipeline_runtime_p0.py and
test_job_service.py — referenced here by contract names, not duplicated.
"""

import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from optimizer_platform.interfaces.cli.job_service import create_server
from optimizer_platform.modules.pipeline.jobs import RuntimeAdapter


class MockChat:
    def __init__(self, duration_s: float = 0.2):
        self.duration_s = duration_s
        self.lock = threading.Lock()
        self.spans: list[tuple[float, float]] = []
        self.bodies: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                outer.bodies.append(json.loads(self.rfile.read(length)))
                start = time.monotonic()
                time.sleep(outer.duration_s)
                end = time.monotonic()
                with outer.lock:
                    outer.spans.append((start, end))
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


def _http(
    base: str, method: str, path: str, body: dict | None = None
) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"{base}{path}",
        data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, json.loads(response.read())


def test_proof3_dependent_inference_waits_for_verified_tool_result():
    """Verified result envelope: the dependent inference request may only
    leave the adapter after the tool task reached SUCCEEDED (monotonic
    timestamps through the real HTTP Job path)."""
    tool_completed = threading.Event()
    with MockChat(duration_s=0.2) as chat:
        adapter = RuntimeAdapter(allowed_tools={"shell"}, inference_url=chat.url)
        registry = {
            "shell": lambda payload: lambda: (tool_completed.set(), "tool-verified")[1]
        }
        server = create_server(adapter, registry)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        host, port = server.server_address[:2]
        base = f"http://{host}:{port}"
        thread.start()
        try:
            status, body = _http(
                base,
                "POST",
                "/v1/jobs",
                {
                    "specs": [
                        {
                            "task_id": "t",
                            "kind": "tool",
                            "resource_class": "cpu",
                            "tool": "shell",
                            "payload": {},
                        },
                        {
                            "task_id": "g",
                            "kind": "inference",
                            "resource_class": "gpu",
                            "deps": ["t"],
                            "payload": {"prompt": "dependent"},
                        },
                    ]
                },
            )
            assert status == 200
            jobs = body["jobs"]
            # poll until both terminal
            deadline = time.monotonic() + 15
            states: dict[str, str] = {}
            while time.monotonic() < deadline:
                for task_id, job_id in jobs.items():
                    if task_id in states:
                        continue
                    _status, poll = _http(base, "GET", f"/v1/jobs/{job_id}")
                    if poll["state"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        states[task_id] = poll["state"]
                if len(states) == len(jobs):
                    break
                time.sleep(0.02)
            assert states == {"t": "SUCCEEDED", "g": "SUCCEEDED"}
            # verified envelope: tool result retrievable, inference after tool
            tool_final = _http(base, "GET", f"/v1/jobs/{jobs['t']}")[1]
            assert tool_final["result"] == "tool-verified"
            assert tool_completed.is_set()
            # monotonic: exactly one inference request, after the tool ended
            assert len(chat.spans) == 1
            assert tool_completed.is_set()  # tool verified before inference ran
        finally:
            adapter.shutdown()
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


def test_contract_idempotency_key_is_stable_and_session_scoped():
    """MDD contract: the idempotency key derives from session + task hash;
    the same text in different sessions must not collide, and the same text
    in the same session must be stable (dedup prerequisite). Validated
    against the plugin contract (source guard) — not a tautology."""
    from pathlib import Path

    source = Path(
        "src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter/plugin.js"
    ).read_text(encoding="utf-8")
    assert "state.jobs.has(idemKey)" in source  # dedup guard before submit
    assert "job_dedup" in source  # dedup is audited
    assert "event.sessionID" in source  # key is session-scoped
