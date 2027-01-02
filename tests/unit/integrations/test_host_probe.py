"""Host probe adapters against real local sockets, processes and file locks (all owned by the test)."""

import fcntl
import json
import os
import signal
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from optimizer_platform.integrations.benchmarks import host_probe as hp


class Router(BaseHTTPRequestHandler):
    version_body: object = {"version": "v237"}
    seen: list = []

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.seen.append(("GET", self.path))
        if self.path == "/running":
            self._send(200, {"running": [{"model": "m"}]})
        elif self.path == "/api/version" and self.version_body is not None:
            self._send(200, self.version_body)
        else:
            self._send(404, b"no")

    def do_POST(self):
        self.seen.append(("POST", self.path))
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._send(200, b"OK")


@pytest.fixture
def router():
    handler = type("H", (Router,), {"seen": []})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, handler
    srv.shutdown()
    srv.server_close()


def probe(srv=None, **kw):
    url = f"http://127.0.0.1:{srv.server_address[1]}" if srv else "http://127.0.0.1:9"
    return hp.HostProbe(
        router_url=url, router_unit="none.service", lease_paths=(), **kw
    )


# ------------------------------------------------ 8. capability detection


@pytest.mark.parametrize(
    "body, unload",
    [
        ({"version": "v237"}, True),
        ({"version": "v400"}, True),
        ({"version": "v12"}, False),
        ({"version": "dev"}, False),
        (None, False),
    ],
)
def test_capabilities_are_detected_without_side_effects(router, body, unload):
    srv, handler = router
    handler.version_body = body
    caps = probe(srv).router_capabilities()
    assert caps.running is True and caps.unload is unload
    assert bool(caps.reasons) is (not unload)
    assert {m for m, _ in handler.seen} == {"GET"}
    assert not any("unload" in path for _, path in handler.seen)


def test_unload_targets_one_quoted_model(router):
    srv, handler = router
    probe(srv).router_unload("a/b 1", 5)
    assert handler.seen == [("POST", "/api/models/unload/a%2Fb%201")]


def test_unreachable_router_raises_a_coded_error():
    with pytest.raises(hp.ProbeError) as e:
        probe().router_running()
    assert e.value.code == "ROUTER_UNREACHABLE"


def test_malformed_running_payload_is_an_error_not_an_empty_list(router):
    srv, handler = router
    handler.do_GET = lambda self: self._send(200, {"unexpected": 1})
    with pytest.raises(hp.ProbeError):
        probe(srv).router_running()


# ------------------------------------------------ 4. leases: observe, never acquire


def test_lease_observation_names_the_real_holder_and_never_creates_or_locks(tmp_path):
    p = probe()
    missing, lock = tmp_path / "missing.lock", tmp_path / "gpu.lock"
    assert p.lease(missing).state == "FREE" and not missing.exists()
    lock.touch()
    assert p.lease(lock).state == "FREE"
    bystander = open(lock)  # open but not locked: must not be reported as a holder
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import fcntl,sys;f=open(sys.argv[1],'a');fcntl.flock(f,2);"
            "print('x',flush=True);sys.stdin.read()",
            str(lock),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    try:
        child.stdout.read(1)
        state = p.lease(lock)
        assert (state.state, state.holders) == ("HELD", (child.pid,))
    finally:
        child.stdin.close()
        child.wait(5)
        bystander.close()
    with open(lock) as fh:
        p.lease(lock)
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)


# ------------------------------------------------ 2. identity-checked signalling


def test_signal_requires_the_same_start_time():
    child = subprocess.Popen(["sleep", "60"])
    try:
        p = probe()
        ident = p.process(child.pid)
        assert ident.ppid == os.getpid()
        reused = hp.ProcessIdentity(
            ident.pid, ident.ppid, ident.starttime + 1, ident.cgroup, ident.exe
        )
        assert p.signal(reused, signal.SIGTERM) is False and child.poll() is None
        assert p.signal(ident, signal.SIGTERM) is True
        assert child.wait(5) == -signal.SIGTERM
    finally:
        child.kill()
        child.wait()
    assert p.process(child.pid) is None


def test_zombie_counts_as_terminated():
    child = subprocess.Popen(["true"])
    os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
    assert probe().process(child.pid) is None
    child.wait()
