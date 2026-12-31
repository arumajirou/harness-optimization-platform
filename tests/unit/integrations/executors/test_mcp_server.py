"""Contract tests for the stdio MCP server (consumer integration proof).

Hard-won lesson (2026-12-31 deadlock incident): a JSON-RPC *notification*
must never wait for a response, and every read must carry a monotonic
deadline.  This module therefore separates:

- ``_notify``: write-only, no read (notifications get no response)
- ``_request``: write + bounded read (selectors + deadline), partial-line
  buffering, EOF detection, response-ID validation, child-process cleanup
  with a bounded kill budget

Every subprocess test has an outer execution budget via these helpers; a
hung server fails the test instead of stalling the suite.
"""
from __future__ import annotations

import json
import os
import selectors
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
SRC = REPO / "src"

READ_BUDGET_SECONDS = 10.0
CLEANUP_BUDGET_SECONDS = 5.0


class McpTestError(RuntimeError):
    """Child crashed, EOF, or protocol violation (wrong ID, bad JSON)."""


class McpTestTimeout(TimeoutError):
    """No complete response arrived within the monotonic deadline."""


def _spawn(telemetry_path: Path, server_args: list[str] | None = None):
    env = dict(
        os.environ,
        PYTHONPATH=str(SRC),
        ADAPTIVE_EXECUTOR_TELEMETRY=str(telemetry_path),
    )
    cmd = server_args or [
        sys.executable,
        "-m",
        "optimizer_platform.integrations.executors.mcp_server",
    ]
    return subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=env,
        cwd=str(REPO),
    )


def _terminate(proc: subprocess.Popen[str]) -> None:
    """Bounded cleanup: close stdin, wait, then SIGKILL; never hangs."""
    if proc.poll() is not None:
        return
    try:
        if proc.stdin:
            proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=CLEANUP_BUDGET_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass
    proc.kill()
    try:
        proc.wait(timeout=CLEANUP_BUDGET_SECONDS)
    except subprocess.TimeoutExpired:  # pragma: no cover - kill is final
        pass


def _notify(proc: subprocess.Popen[str], message: dict) -> None:
    """Notifications: write-only.  Reading here would deadlock by design."""
    assert "id" not in message, "notification must not carry an id"
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()


def _read_line_bounded(
    proc: subprocess.Popen[str], deadline: float, buffer: list[str]
) -> str:
    """Read one complete line with a monotonic deadline; handles EOF and
    partial messages (data arriving without a newline)."""
    selector = selectors.DefaultSelector()
    fd = proc.stdout.fileno() if proc.stdout is not None else None
    assert fd is not None
    selector.register(fd, selectors.EVENT_READ)
    try:
        while True:
            if buffer and "\n" in buffer[0]:
                line, _, rest = buffer[0].partition("\n")
                buffer[0] = rest
                return line
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpTestTimeout("no response within deadline")
            events = selector.select(timeout=min(remaining, 0.1))
            if not events:
                if proc.poll() is not None:
                    raise McpTestError("child exited without responding")
                continue
            chunk = os.read(fd, 4096)
            if not chunk:
                raise McpTestError("child closed stdout (EOF)")
            buffer[0] += chunk.decode("utf-8", errors="replace")
    finally:
        selector.close()


def _request(
    proc: subprocess.Popen[str],
    message: dict,
    *,
    timeout: float = READ_BUDGET_SECONDS,
    buffer: list[str] | None = None,
    expect_id: object = ...,
) -> dict:
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()
    deadline = time.monotonic() + timeout
    line = _read_line_bounded(proc, deadline, buffer if buffer is not None else [""])
    try:
        response = json.loads(line)
    except json.JSONDecodeError as exc:
        raise McpTestError(f"non-JSON response: {line[:80]!r}") from exc
    expected = message.get("id") if expect_id is ... else expect_id
    if expected is not None and response.get("id") != expected:
        raise McpTestError(
            f"response id mismatch: sent {expected!r}, got {response.get('id')!r}"
        )
    return response


def _read_telemetry(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# handshake / basic contract
# ---------------------------------------------------------------------------


def test_initialize_and_tools_list(tmp_path: Path):
    proc = _spawn(tmp_path / "tel.jsonl")
    buffer: list[str] = [""]
    try:
        init = _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        assert init["result"]["protocolVersion"]
        assert init["result"]["serverInfo"]["name"] == "adaptive-executor"
        # notification: write-only, then prove the server is still responsive
        _notify(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        listing = _request(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, buffer=buffer)
        names = {t["name"] for t in listing["result"]["tools"]}
        assert names == {"adaptive_execute", "adaptive_batch"}
    finally:
        _terminate(proc)


def test_notification_gets_no_response(tmp_path: Path):
    """A notification must never produce a response line (deadlock guard)."""
    proc = _spawn(tmp_path / "tel.jsonl")
    buffer: list[str] = [""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        _notify(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
        # short bounded wait: nothing may arrive for the notification
        with pytest.raises(McpTestTimeout):
            _read_line_bounded(proc, time.monotonic() + 0.4, buffer)
        # and the very next request still works (no desync, no deadlock)
        resp = _request(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, buffer=buffer)
        assert "result" in resp
    finally:
        _terminate(proc)


def test_execute_call_proves_path_with_correlation_and_telemetry(tmp_path: Path):
    proc = _spawn(tmp_path / "tel.jsonl")
    buffer: list[str] = [""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        resp = _request(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "adaptive_execute",
                    "arguments": {
                        "command": [sys.executable, "-c", "print('mcp-ok')"],
                        "cwd": str(tmp_path),
                    },
                },
            },
            buffer=buffer,
        )
        payload = json.loads(resp["result"]["content"][0]["text"])
        assert payload["success"] is True
        assert "mcp-ok" in payload["stdout"]
        cid = payload["correlation_id"]
        assert cid
        found = [r for r in _read_telemetry(tmp_path / "tel.jsonl") if r["correlation_id"] == cid]
        assert found and found[0]["consumer"] == "mcp" and found[0]["success"]
    finally:
        _terminate(proc)


def test_batch_call_respects_dependencies(tmp_path: Path):
    proc = _spawn(tmp_path / "tel2.jsonl")
    buffer: list[str] = [""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        resp = _request(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "adaptive_batch",
                    "arguments": {
                        "cwd": str(tmp_path),
                        "tasks": [
                            {"id": "b", "command": [sys.executable, "-c", "print(2)"], "depends_on": ["a"]},
                            {"id": "a", "command": [sys.executable, "-c", "print(1)"]},
                        ],
                    },
                },
            },
            buffer=buffer,
        )
        payload = json.loads(resp["result"]["content"][0]["text"])
        assert payload["success"]
        assert payload["order"].index("start:a") < payload["order"].index("start:b")
    finally:
        _terminate(proc)


def test_shell_string_rejected_server_survives(tmp_path: Path):
    proc = _spawn(tmp_path / "tel3.jsonl")
    buffer: list[str] = [""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        resp = _request(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "adaptive_execute",
                    "arguments": {"command": "echo hi; rm -rf ~", "cwd": str(tmp_path)},
                },
            },
            buffer=buffer,
        )
        assert "error" in resp  # argv array required
        resp2 = _request(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "adaptive_execute", "arguments": {"command": ["true"], "cwd": str(tmp_path)}},
            },
            buffer=buffer,
        )
        assert "result" in resp2
    finally:
        _terminate(proc)


def test_unknown_tool_and_method_errors(tmp_path: Path):
    proc = _spawn(tmp_path / "tel4.jsonl")
    buffer: list[str] = [""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        r1 = _request(
            proc,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
            buffer=buffer,
        )
        assert r1["error"]["code"] == -32602
        r2 = _request(proc, {"jsonrpc": "2.0", "id": 3, "method": "bogus/method"}, buffer=buffer)
        assert r2["error"]["code"] == -32601
    finally:
        _terminate(proc)


# ---------------------------------------------------------------------------
# deadlock-regression suite (incident 2026-12-31): bounded reads, EOF,
# partial messages, wrong IDs, delayed responses, child crashes
# ---------------------------------------------------------------------------

_FAKE_ECHO_SERVER = r"""
import json, sys, time
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    if "id" not in msg:
        continue  # notification: never respond
    if msg.get("method") == "slow":
        time.sleep(0.6)
    if msg.get("method") == "crash":
        sys.exit(3)
    resp = {"jsonrpc": "2.0", "id": msg["id"], "result": {"echo": msg.get("method")}}
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()
"""

# A server that reads but NEVER responds (missing-response regression).
_FAKE_SWALLOW_SERVER = (
    "import json, sys\n"
    "for line in sys.stdin:\n"
    "    try:\n"
    "        json.loads(line)\n"
    "    except Exception:\n"
    "        pass\n"
)


def _fake_server(code: str = _FAKE_ECHO_SERVER):
    return [sys.executable, "-c", code]


def test_missing_response_times_out_bounded():
    """Server that swallows a request: client must time out, not hang."""
    proc = _spawn(Path("/dev/null"), server_args=_fake_server(_FAKE_SWALLOW_SERVER))
    buffer: list[str] = [""]
    try:
        with pytest.raises(McpTestTimeout):
            _request(
                proc,
                {"jsonrpc": "2.0", "id": 7, "method": "tools/list"},
                timeout=0.5,
                buffer=buffer,
            )
    finally:
        _terminate(proc)


def test_delayed_response_within_budget_and_timeout_without():
    proc = _spawn(Path("/dev/null"), server_args=_fake_server())
    buffer: list[str] = [""]
    try:
        start = time.monotonic()
        resp = _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "slow"}, timeout=3.0, buffer=buffer)
        elapsed = time.monotonic() - start
        assert resp["result"]["echo"] == "slow"
        assert elapsed >= 0.5
    finally:
        _terminate(proc)
    # same server behaviour, tighter budget → bounded timeout detection
    proc = _spawn(Path("/dev/null"), server_args=_fake_server())
    buffer = [""]
    try:
        start = time.monotonic()
        with pytest.raises(McpTestTimeout):
            _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "slow"}, timeout=0.2, buffer=buffer)
        detection = time.monotonic() - start
        assert detection < 1.5  # timeout detected at the deadline, not later
    finally:
        _terminate(proc)


def test_malformed_json_line_gets_parse_error_and_server_survives(tmp_path: Path):
    proc = _spawn(tmp_path / "tel5.jsonl")
    buffer: list[str] = [""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        proc.stdin.write("{not json at all\n")
        proc.stdin.flush()
        err = _request(proc, {"jsonrpc": "2.0", "id": None, "method": "__probe__"}, timeout=5.0, buffer=buffer, expect_id=None)
        # the probe itself must be answered (-32601) proving the server lived;
        # the parse error may arrive before or interleaved — drain until seen
        # (server answers parse errors with id None)
        if err.get("error", {}).get("code") != -32700:
            line = _read_line_bounded(proc, time.monotonic() + 2.0, buffer)
            parsed = json.loads(line)
            assert parsed.get("error", {}).get("code") == -32700
        resp = _request(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, buffer=buffer)
        assert "result" in resp
    finally:
        _terminate(proc)


def test_wrong_response_id_detected():
    wrong_id = _FAKE_ECHO_SERVER.replace('"id": msg["id"]', '"id": 999')
    proc = _spawn(Path("/dev/null"), server_args=_fake_server(wrong_id))
    buffer: list[str] = [""]
    try:
        with pytest.raises(McpTestError, match="id mismatch"):
            _request(proc, {"jsonrpc": "2.0", "id": 42, "method": "tools/list"}, timeout=2.0, buffer=buffer)
    finally:
        _terminate(proc)


def test_child_crash_eof_is_reported_not_hung():
    proc = _spawn(Path("/dev/null"), server_args=_fake_server())
    buffer: list[str] = [""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "crash"}, timeout=2.0, buffer=buffer)
        pytest.fail("expected McpTestError for crashed child")
    except McpTestError:
        pass  # crash exits before writing → EOF or early-exit detection
    finally:
        _terminate(proc)
        assert proc.poll() is not None


def test_partial_message_buffering(tmp_path: Path):
    """Half a line, then the rest: server still answers exactly once."""
    proc = _spawn(tmp_path / "tel6.jsonl")
    buffer: list[str] = [""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        msg = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        proc.stdin.write(msg[: len(msg) // 2])
        proc.stdin.flush()
        time.sleep(0.15)  # server is now blocked on an incomplete line
        proc.stdin.write(msg[len(msg) // 2 :] + "\n")
        proc.stdin.flush()
        resp = _request_from_buffer(proc, buffer)
        assert "result" in resp
    finally:
        _terminate(proc)


def _request_from_buffer(proc: subprocess.Popen[str], buffer: list[str]) -> dict:
    line = _read_line_bounded(proc, time.monotonic() + READ_BUDGET_SECONDS, buffer)
    return json.loads(line)


def test_terminate_is_bounded_even_when_server_ignores_stdin_close():
    """Cleanup budget: a server that never exits must still be reaped."""
    stubborn = "import time\nwhile True:\n    time.sleep(0.2)\n"
    proc = _spawn(Path("/dev/null"), server_args=_fake_server(stubborn))
    start = time.monotonic()
    _terminate(proc)
    elapsed = time.monotonic() - start
    assert proc.poll() is not None
    assert elapsed < CLEANUP_BUDGET_SECONDS + 1.0