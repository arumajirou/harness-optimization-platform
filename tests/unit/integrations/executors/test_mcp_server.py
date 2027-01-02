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
    """Bounded cleanup with a TOTAL deadline: close stdin, wait, SIGKILL,
    wait again — the whole operation stays within CLEANUP_BUDGET_SECONDS
    (plus a small kill grace), never 2x the budget."""
    if proc.poll() is not None:
        return
    deadline = time.monotonic() + CLEANUP_BUDGET_SECONDS
    try:
        if proc.stdin:
            proc.stdin.close()
    except OSError:
        pass
    first_wait = max(0.0, deadline - time.monotonic())
    try:
        proc.wait(timeout=first_wait)
        return
    except subprocess.TimeoutExpired:
        pass
    proc.kill()
    grace = max(0.5, deadline - time.monotonic() + 0.5)
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:  # pragma: no cover - kill is final
        pass


def _write_bounded(
    proc: subprocess.Popen[str], payload: str, *, deadline: float
) -> None:
    """Write with a monotonic deadline (R01): a server that stops reading
    must fail the test with McpTestTimeout, never block forever."""
    assert proc.stdin is not None and proc.stdout is not None
    fd = proc.stdin.fileno()
    data = payload.encode("utf-8")
    selector = selectors.DefaultSelector()
    selector.register(fd, selectors.EVENT_WRITE)
    try:
        view = memoryview(data)
        while view:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpTestTimeout("stdin write stalled past deadline")
            events = selector.select(timeout=min(remaining, 0.1))
            if not events:
                if proc.poll() is not None:
                    raise McpTestError("child exited while writing")
                continue
            written = os.write(fd, view[:4096])
            view = view[written:]
    except OSError as exc:
        raise McpTestError(f"child exited while writing: {exc}") from exc
    finally:
        selector.close()
    # ensure the text-mode wrapper does not hold buffered bytes
    try:
        proc.stdin.flush()
    except (OSError, ValueError):
        pass


def _notify(proc: subprocess.Popen[str], message: dict) -> None:
    """Notifications: write-only.  Reading here would deadlock by design."""
    assert "id" not in message, "notification must not carry an id"
    _write_bounded(
        proc, json.dumps(message) + "\n",
        deadline=time.monotonic() + READ_BUDGET_SECONDS,
    )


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
            if buffer and b"\n" in buffer[0]:
                raw, _, rest = buffer[0].partition(b"\n")
                buffer[0] = rest
                return raw.decode("utf-8", errors="replace")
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
            buffer[0] += chunk
    finally:
        selector.close()


def _request(
    proc: subprocess.Popen[str],
    message: dict,
    *,
    timeout: float = READ_BUDGET_SECONDS,
    buffer: list[bytes] | None = None,
    expect_id: object = ...,
) -> dict:
    _write_bounded(
        proc,
        json.dumps(message) + "\n",
        deadline=time.monotonic() + timeout,
    )
    deadline = time.monotonic() + timeout
    line = _read_line_bounded(proc, deadline, buffer if buffer is not None else [b""])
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
    buffer: list[bytes] = [b""]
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
    buffer: list[bytes] = [b""]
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
    buffer: list[bytes] = [b""]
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
    buffer: list[bytes] = [b""]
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
    buffer: list[bytes] = [b""]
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
    buffer: list[bytes] = [b""]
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


def test_missing_required_params_report_invalid_params(tmp_path: Path):
    """Regression (cycle J live probe): required args must surface as JSON-RPC
    invalid params (-32602) with actionable messages, never as
    '-32603 internal error: <KeyError>' (KeyError str() is just the key)."""
    proc = _spawn(tmp_path / "tel-params.jsonl")
    buffer: list[bytes] = [b""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        cases = [
            (2, "adaptive_execute", {"command": ["true"]}),          # missing cwd
            (3, "adaptive_execute", {"cwd": str(tmp_path)}),         # missing command
            (4, "adaptive_batch", {"cwd": str(tmp_path)}),           # missing tasks
            (5, "adaptive_batch", {"tasks": [{"id": "a", "command": ["true"]}]}),  # missing cwd
        ]
        for req_id, tool, args in cases:
            r = _request(
                proc,
                {
                    "jsonrpc": "2.0", "id": req_id, "method": "tools/call",
                    "params": {"name": tool, "arguments": args},
                },
                buffer=buffer,
            )
            assert "error" in r, f"{tool} with args {sorted(args)} should error"
            assert r["error"]["code"] == -32602, f"{tool}: got {r['error']}"
            assert "internal error" not in r["error"]["message"]
        # server survives and still answers
        r = _request(proc, {"jsonrpc": "2.0", "id": 9, "method": "tools/list"}, buffer=buffer)
        assert "result" in r
    finally:
        _terminate(proc)


def test_nested_task_and_timeout_validation_no_secret_echo(tmp_path: Path):
    """Independent-review regressions (cycle K, codex read-only review):
    nested task fields must map to -32602 naming the field, and invalid
    timeout_seconds must never echo the supplied value."""
    sentinel = "SENTINEL-SECRET-DO-NOT-ECHO"
    proc = _spawn(tmp_path / "tel-k.jsonl")
    buffer: list[bytes] = [b""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        cases = [
            (2, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"command": ["true"]}]}, "'id'"),
            (3, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"id": "a"}]}, "'command'"),
            (4, "adaptive_batch", {"cwd": str(tmp_path), "tasks": ["not-an-object"]}, "must be an object"),
            (5, "adaptive_execute", {"command": ["true"], "cwd": str(tmp_path), "timeout_seconds": sentinel}, "timeout_seconds"),
        ]
        for req_id, tool, args, expect in cases:
            r = _request(proc, {"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
                                "params": {"name": tool, "arguments": args}}, buffer=buffer)
            assert "error" in r, f"{tool}: expected -32602, got {r}"
            assert r["error"]["code"] == -32602, f"{tool}: got {r['error']}"
            assert expect in r["error"]["message"], f"{tool}: message lacks {expect!r}: {r['error']}"
            if sentinel in args.values():
                assert sentinel not in r["error"]["message"]
        # L09 round-2 boundaries: invalid types/values map to -32602 without echoing secrets
        boundary = [
            (6, "adaptive_execute", {"command": ["true"], "cwd": str(tmp_path), "timeout_seconds": True}, "timeout_seconds"),
            (7, "adaptive_execute", {"command": ["true"], "cwd": str(tmp_path), "timeout_seconds": 0}, "timeout_seconds"),
            (8, "adaptive_execute", {"command": ["true"], "cwd": str(tmp_path / "missing-dir")}, "cwd"),
            (9, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"id": "a", "command": {"x": 1}}]}, "argv"),
            (10, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"id": None, "command": ["true"]}]}, "'id'"),
            (11, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"id": "a", "command": ["true"], "writer": "yes"}]}, "writer"),
            (12, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"id": "a", "command": ["true"]}], "max_concurrency": sentinel}, "max_concurrency"),
            (13, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"id": "a", "command": ["true"]}], "max_concurrency": 2.5}, "max_concurrency"),
            (14, "adaptive_execute", {"command": ["true"], "cwd": str(tmp_path), "timeout_seconds": 10 ** 400}, "timeout_seconds"),
            (15, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"id": "a", "command": ["true", 1]}]}, "argv"),
            (16, "adaptive_batch", {"cwd": str(tmp_path), "tasks": [{"id": "a", "command": ["true"], "depends_on": "ab"}]}, "depends_on"),
            (17, "adaptive_execute", {"command": ["true"], "cwd": str(tmp_path), "timeout_seconds": 1e308}, "timeout_seconds"),
            (18, "adaptive_execute", {"command": ["true"], "cwd": str(tmp_path), "timeout_seconds": 3_000_000}, "timeout_seconds"),
        ]
        for req_id, tool, args, expect in boundary:
            r = _request(proc, {"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
                                "params": {"name": tool, "arguments": args}}, buffer=buffer)
            assert "error" in r, f"{tool}: expected -32602, got {r}"
            assert r["error"]["code"] == -32602, f"{tool}: got {r['error']}"
            assert expect in r["error"]["message"], f"{tool}: message lacks {expect!r}"
            if sentinel in args.values():
                assert sentinel not in r["error"]["message"]
        r = _request(proc, {"jsonrpc": "2.0", "id": 9, "method": "tools/list"}, buffer=buffer)
        assert "result" in r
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
    buffer: list[bytes] = [b""]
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
    buffer: list[bytes] = [b""]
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
    buffer = [b""]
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
    buffer: list[bytes] = [b""]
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
    buffer: list[bytes] = [b""]
    try:
        with pytest.raises(McpTestError, match="id mismatch"):
            _request(proc, {"jsonrpc": "2.0", "id": 42, "method": "tools/list"}, timeout=2.0, buffer=buffer)
    finally:
        _terminate(proc)


def test_child_crash_eof_is_reported_not_hung():
    proc = _spawn(Path("/dev/null"), server_args=_fake_server())
    buffer: list[bytes] = [b""]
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
    buffer: list[bytes] = [b""]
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

# ---------------------------------------------------------------------------
# finding-specific regressions (R01/R02/R04, cycle 2026-12-31f)
# ---------------------------------------------------------------------------


def test_stdin_write_stall_times_out_bounded():
    """R01: a server that never reads must not wedge the client writer."""
    # select-loop: readable stdin (our backlog or EOF) ends the server, but
    # it never drains the pipe, so a 512KB write still stalls on POLLOUT
    nonreader = (
        "import select, sys\n"
        "while True:\n"
        "    r, _, _ = select.select([sys.stdin], [], [], 0.2)\n"
        "    if r:\n"
        "        break\n"
    )
    proc = _spawn(Path("/dev/null"), server_args=_fake_server(nonreader))
    try:
        start = time.monotonic()
        with pytest.raises((McpTestTimeout, McpTestError)):
            _write_bounded(
                proc,
                "x" * (512 * 1024),  # far beyond any pipe buffer
                deadline=time.monotonic() + 0.5,
            )
        assert time.monotonic() - start < 3.0
    finally:
        _terminate(proc)


def test_cleanup_stays_within_total_budget():
    """R02: stubborn server cleanup must not take 2x the budget."""
    stubborn = "import time\nwhile True:\n    time.sleep(0.2)\n"
    proc = _spawn(Path("/dev/null"), server_args=_fake_server(stubborn))
    start = time.monotonic()
    _terminate(proc)
    elapsed = time.monotonic() - start
    assert proc.poll() is not None
    assert elapsed < CLEANUP_BUDGET_SECONDS + 1.0


def test_utf8_multibyte_split_across_chunks(tmp_path: Path):
    """R04: a multi-byte character split across reads must decode cleanly."""
    splitter = r"""
import json, sys, time
msg = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"text": "héllo✓"}}, ensure_ascii=False)
raw = msg.encode("utf-8")
cut = raw.index("✓".encode("utf-8")) + 1  # split INSIDE the ✓ character
sys.stdout.buffer.write(raw[:cut]); sys.stdout.buffer.flush()
time.sleep(0.1)
sys.stdout.buffer.write(raw[cut:] + b"\n"); sys.stdout.buffer.flush()
time.sleep(0.05)
"""
    proc = _spawn(tmp_path / "tel-u8.jsonl", server_args=_fake_server(splitter))
    buffer: list[bytes] = [b""]
    try:
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 9, "method": "x"}) + "\n")
        proc.stdin.flush()
        # read the split response directly through the bounded reader
        deadline = time.monotonic() + 5.0
        line = _read_line_bounded(proc, deadline, buffer)
        parsed = json.loads(line)
        assert parsed["result"]["text"] == "héllo✓"
    finally:
        _terminate(proc)


# ---------------------------------------------------------------------------
# R03 (cwd allowlist) and R09 (MCP lifecycle) regressions
# ---------------------------------------------------------------------------


def test_protocol_version_echo_and_unsupported_fallback(tmp_path: Path):
    proc = _spawn(tmp_path / "tel-r09.jsonl")
    buffer: list[bytes] = [b""]
    try:
        r = _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": "2025-03-26"}}, buffer=buffer)
        assert r["result"]["protocolVersion"] == "2025-03-26"
        r2 = _request(proc, {"jsonrpc": "2.0", "id": 2, "method": "initialize",
                             "params": {"protocolVersion": "1999-01-01"}}, buffer=buffer)
        assert r2["result"]["protocolVersion"] == "2024-11-05"  # server default
    finally:
        _terminate(proc)


def test_cancel_notification_gets_no_response(tmp_path: Path):
    proc = _spawn(tmp_path / "tel-r09b.jsonl")
    buffer: list[bytes] = [b""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        _notify(proc, {"jsonrpc": "2.0", "method": "notifications/cancelled",
                       "params": {"requestId": 1, "reason": "test"}})
        with pytest.raises(McpTestTimeout):
            _read_line_bounded(proc, time.monotonic() + 0.4, buffer)
        resp = _request(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, buffer=buffer)
        assert "result" in resp
    finally:
        _terminate(proc)


def test_cwd_allowlist_enforced(tmp_path: Path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    env_extra = {"ADAPTIVE_EXECUTOR_ALLOWED_ROOTS": str(allowed)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "optimizer_platform.integrations.executors.mcp_server"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, cwd=str(REPO),
        env=dict(os.environ, PYTHONPATH=str(SRC),
                 ADAPTIVE_EXECUTOR_TELEMETRY=str(tmp_path / "tel-r03.jsonl"),
                 **env_extra),
    )
    buffer: list[bytes] = [b""]
    try:
        _request(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, buffer=buffer)
        denied = _request(proc, {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "adaptive_execute",
                       "arguments": {"command": ["true"], "cwd": str(outside)}},
        }, buffer=buffer)
        assert "error" in denied  # PermissionError mapped to JSON-RPC error
        ok = _request(proc, {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "adaptive_execute",
                       "arguments": {"command": ["true"], "cwd": str(allowed)}},
        }, buffer=buffer)
        assert "result" in ok and not ok["result"].get("isError", False)
    finally:
        _terminate(proc)
