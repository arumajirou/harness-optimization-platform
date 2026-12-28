"""M1 evidence: the local execution path attempts no network I/O.

Companion to ``test_live_call_policy.py``: that file asserts *what* the
policy validates (boundary outcomes); this file asserts that the disabled
local path performs *no* network I/O at all (M1 absence evidence).
"""
from __future__ import annotations

import socket
import urllib.request

import pytest

from optimizer_platform.integrations.fakes import FakeModelBackend, FakeRunner
from optimizer_platform.integrations.models.live_call_policy import LiveCallPolicy


def _install_io_stubs(monkeypatch) -> list[str]:
    """Replace network I/O entry points with recording stubs that raise.

    Returns the list of recorded attempt names; it must stay empty for any
    local execution path under test.  ``test_io_stubs_catch_real_io_attempts``
    proves the stubs fire on real I/O, so an empty list is meaningful.
    """
    attempts: list[str] = []

    def _recorder(name: str):
        def _stub(*args, **kwargs):
            attempts.append(name)
            raise AssertionError(f"unexpected network I/O attempt: {name}")

        return _stub

    monkeypatch.setattr(socket, "socket", _recorder("socket.socket"))
    monkeypatch.setattr(socket, "create_connection", _recorder("socket.create_connection"))
    monkeypatch.setattr(urllib.request, "urlopen", _recorder("urllib.request.urlopen"))
    return attempts


def test_io_stubs_catch_real_io_attempts(monkeypatch) -> None:
    """The recorder must detect and record real I/O, so absence below has teeth."""
    attempts = _install_io_stubs(monkeypatch)

    for call in (
        lambda: socket.socket(),
        lambda: socket.create_connection(("127.0.0.1", 9)),
        lambda: urllib.request.urlopen("https://example.invalid"),
    ):
        with pytest.raises(AssertionError):
            call()

    assert attempts == ["socket.socket", "socket.create_connection", "urllib.request.urlopen"]


def test_no_io_when_policy_disabled(monkeypatch) -> None:
    """A disabled policy plus the fake execution path completes with zero I/O attempts."""
    attempts = _install_io_stubs(monkeypatch)

    plan = LiveCallPolicy.from_mapping({}).validate()
    assert plan["state"] == "disabled"
    assert plan["live_call"] == "DISABLED"
    assert plan["model_download"] == "DISABLED"
    assert plan["execution_allowed"] is False

    # The fake model path actually runs to completion (not skipped).
    backend = FakeModelBackend(response_text="fake response")
    response = backend.generate(prompt="hello", model_ref="fake-model")
    assert response.text == "fake response"
    assert backend.calls == [("hello", "fake-model")]

    # The fake execution path completes with a PASS-equivalent result.
    runner = FakeRunner()
    result = runner.run("local-demo", fn=lambda: ({"answer": "ok"}, 0))
    assert result.terminal_status == "SUCCEEDED"
    assert result.output == {"answer": "ok"}
    assert runner.call_count == 1

    assert attempts == []


def test_validation_performs_no_io(monkeypatch) -> None:
    """Even the boundary-violating validation path performs no network I/O."""
    attempts = _install_io_stubs(monkeypatch)

    config = {
        "allow_external": True,
        "allow_model_download": False,
        "endpoint": "https://api.example.com/v1",
        "model_ref": "model@sha256:abc123",
        "budget_micro_usd": 0,  # boundary violation: budget must be positive
        "data_scope": "approved",
        "credential_env": "TEST_MODEL_API_KEY",
        "approval_ref": "operator-approval-1",
    }
    with pytest.raises(ValueError, match="budget"):
        LiveCallPolicy.from_mapping(config).validate()

    assert attempts == []
