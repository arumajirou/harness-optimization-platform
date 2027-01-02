"""F07 (Issue #20): dependency audit, license and send-scope evidence boundary.

Everything here is offline: the SBOM is generated from the committed uv.lock
(never modified), the audit database is the synthetic in-repo fixture, and the
send-scope tests use a loopback canary server plus an injected fake client.
No network advisory lookup is performed (G7); advisory entries in the fixture
are simulated (ids prefixed ``SYNTH-``) and no real secret value appears in
any fixture, test, or assertion output.  No ``importorskip`` is used: a skip
would never count as PASS here.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
import tomllib
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from optimizer_platform.contracts.events import Event
from optimizer_platform.integrations.telemetry.destination_policy import (
    TelemetryDestinationPolicy,
)
from optimizer_platform.integrations.telemetry.opik import OpikEventSink, TelemetryError
from optimizer_platform.modules.operations.dependency_audit import (
    audit_sbom,
    license_audit,
    sbom_from_lock,
    sbom_package_names,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK_PATH = REPO_ROOT / "uv.lock"
FIXTURE_DB_PATH = REPO_ROOT / "tests" / "fixtures" / "release_audit_db.json"
SBOM_SCRIPT = REPO_ROOT / "scripts" / "sbom_report.py"

# Lock digest recorded in docs/implementation/DEV_VERIFY.md (F04 gate value).
# 2027-01-01: refreshed for the main-union merge (d13a6db): uv.lock gained exactly
# { name = "pydantic" } + { name = "pydantic", specifier = ">=2" } (main's pyproject);
# prior digest 626518e... was the cb47c9e lock; `uv lock --check --offline` exit 0.
# 2027-01-02: refreshed for the full-merge sync (main 2d68dde, PRs #66/#67/#69 merged):
# uv.lock is the git auto-merge union of both sides — main's dev/qa packages added
# (bandit, mypy, ruff, semgrep, pip-audit, pre-commit, pytest-cov/xdist/benchmark,
# cryptography, mcp, ...), zero removals, click/rich/typer resolved to main's pins;
# `uv lock --check` exit 0; prior digest 01bd092... was the 83daafa lock.
RECORDED_LOCK_DIGEST = (
    "704744b40453c01f3677b5dad2099f700483d52a11790075310814144cca134b"
)
# Synthetic canary used to prove redaction; not a real credential.
CANARY_SECRET = "SYNTH-CANARY-8f2a-not-a-real-credential"
# Fixed clock so expiry behaviour never depends on wall time.
NOW = "2026-12-28"


class _RecordingTrace:
    def __init__(self, client: RecordingClient, kwargs: dict[str, Any]) -> None:
        self.client = client
        self.kwargs = kwargs

    def end(self, **kwargs: Any) -> None:
        self.client.ended.append((self.kwargs, kwargs))


class RecordingClient:
    """Injected fake telemetry client: records what the sink would transmit."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.ended: list[tuple[dict[str, Any], dict[str, Any]]] = []

    def trace(self, **kwargs: Any) -> _RecordingTrace:
        self.calls.append(kwargs)
        return _RecordingTrace(self, kwargs)

    def flush(self, timeout: Any = None) -> bool:
        return True


def _load_lock() -> dict[str, Any]:
    return tomllib.loads(LOCK_PATH.read_text(encoding="utf-8"))


def _load_fixture_db() -> dict[str, Any]:
    return json.loads(FIXTURE_DB_PATH.read_text(encoding="utf-8"))


def _event() -> Event:
    return Event(
        event_id="event-1",
        experiment_id="exp-1",
        kind="trial_finished",
        payload={
            "api_key": CANARY_SECRET,
            "nested": {"password": CANARY_SECRET, "token": CANARY_SECRET},
            "value": 1,
        },
    )


def test_sbom_covers_all_extras_from_same_lock() -> None:
    lock = _load_lock()
    sbom = sbom_from_lock(lock, RECORDED_LOCK_DIGEST)

    assert sbom["lock_digest"] == RECORDED_LOCK_DIGEST
    lock_names = {pkg["name"] for pkg in lock["package"]}
    lock_versions = {pkg["name"]: pkg["version"] for pkg in lock["package"]}

    base_names = {entry["name"] for entry in sbom["base"]}
    extras = sbom["extras"]
    assert {"dev", "optuna", "opik", "oss"} <= set(extras)

    def versions(extra: str) -> dict[str, str]:
        return {entry["name"]: entry["version"] for entry in extras[extra]}

    # Every reported package resolves inside the same lock (no fabrication).
    all_reported = base_names | {
        n for e in extras.values() for n in (p["name"] for p in e)
    }
    assert all_reported <= lock_names
    # Base requirement (pyyaml) and per-extra closures match the lock versions.
    assert "pyyaml" in base_names
    assert versions("dev")["pytest"] == lock_versions["pytest"]
    assert "iniconfig" in versions("dev") and "pluggy" in versions("dev")
    assert versions("optuna")["optuna"] == lock_versions["optuna"]
    assert "sqlalchemy" in versions("optuna")  # transitive edge followed
    assert versions("opik")["opik"] == lock_versions["opik"]
    assert "optuna" in versions("oss") and "opik" in versions("oss")


def test_sbom_report_cli_is_deterministic_and_detects_lock_changes(
    tmp_path: Path,
) -> None:
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    command = [sys.executable, str(SBOM_SCRIPT), "--lock", str(LOCK_PATH)]

    first = subprocess.run(
        command, capture_output=True, text=True, cwd=REPO_ROOT, env=env
    )  # noqa: PLW1510
    second = subprocess.run(
        command, capture_output=True, text=True, cwd=REPO_ROOT, env=env
    )  # noqa: PLW1510
    assert first.returncode == 0, first.stderr
    assert second.returncode == 0, second.stderr
    assert first.stdout == second.stdout  # byte-identical, deterministic output

    report = json.loads(first.stdout)
    assert report["lock_digest"] == RECORDED_LOCK_DIGEST

    # A tampered lock version changes the SBOM digest (digest is lock-bound).
    tampered_text = LOCK_PATH.read_text(encoding="utf-8").replace(
        'name = "pytest"\nversion = "9.2.0"', 'name = "pytest"\nversion = "9.9.9"', 1
    )
    assert tampered_text != LOCK_PATH.read_text(encoding="utf-8")
    tampered_lock = tmp_path / "tampered.lock"
    tampered_lock.write_text(tampered_text, encoding="utf-8")
    tampered = subprocess.run(  # noqa: PLW1510
        [sys.executable, str(SBOM_SCRIPT), "--lock", str(tampered_lock)],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
    )
    assert tampered.returncode == 0, tampered.stderr
    tampered_report = json.loads(tampered.stdout)
    assert tampered_report["sbom_digest"] != report["sbom_digest"]
    assert tampered_report["lock_digest"] != RECORDED_LOCK_DIGEST


def test_simulated_vulnerability_is_detected() -> None:
    sbom = sbom_from_lock(_load_lock(), RECORDED_LOCK_DIGEST)
    result = audit_sbom(sbom, _load_fixture_db(), now=NOW)

    assert result.status == "DETERMINED"
    severities = {finding.entry_id: finding.severity for finding in result.findings}
    # The fixture carries two simulated advisories; both must be detected.
    assert severities.get("SYNTH-0001") == "high"
    assert severities.get("SYNTH-0002") == "medium"
    packages = {finding.package for finding in result.findings}
    assert {"pytest", "opik"} <= packages


def test_missing_audit_db_is_undetermined_not_pass() -> None:
    sbom = sbom_from_lock(_load_lock(), RECORDED_LOCK_DIGEST)
    result = audit_sbom(sbom, None, now=NOW)

    assert result.status == "UNDETERMINED"
    assert "missing" in result.reason
    assert result.findings == ()


def test_expired_audit_db_is_undetermined() -> None:
    sbom = sbom_from_lock(_load_lock(), RECORDED_LOCK_DIGEST)
    db = _load_fixture_db()
    db["expires_at"] = "2026-12-27"  # one day before the fixed clock
    result = audit_sbom(sbom, db, now=NOW)

    assert result.status == "UNDETERMINED"
    assert "expired" in result.reason
    assert result.findings == ()
    # The committed fixture itself is still valid at the fixed clock.
    fresh = audit_sbom(sbom, _load_fixture_db(), now=NOW)
    assert fresh.status == "DETERMINED"


def test_license_audit_marks_unconfirmed_without_fabrication() -> None:
    sbom = sbom_from_lock(_load_lock(), RECORDED_LOCK_DIGEST)
    determinations = _load_fixture_db()["license_determinations"]
    reported = sbom_package_names(sbom)

    findings = {
        finding.package: finding for finding in license_audit(reported, determinations)
    }
    assert findings["pytest"].status == "CONFIRMED"
    assert findings["pytest"].license == "MIT"
    # Packages without a recorded determination stay honestly unconfirmed.
    unknown = sorted(n for n in reported if n not in determinations)
    assert unknown, "fixture must leave at least one package unconfirmed"
    for name in unknown:
        assert findings[name].status == "UNCONFIRMED"
        assert findings[name].license is None
    # Restricted-licence diagnostic works when a list is injected (the repo
    # defines no allow-list yet, so the default is empty and nothing is banned).
    restricted = license_audit(["pytest"], determinations, restricted=("MIT",))
    assert restricted[0].status == "RESTRICTED"
    assert license_audit(["pytest"], determinations)[0].status == "CONFIRMED"


def test_adapter_license_fields_agree_with_determinations() -> None:
    adapters = yaml.safe_load(
        (REPO_ROOT / "catalog" / "oss_adapters.yaml").read_text("utf-8")
    )
    by_id = {candidate["id"]: candidate for candidate in adapters["candidates"]}
    determinations = _load_fixture_db()["license_determinations"]
    sbom = sbom_from_lock(_load_lock(), RECORDED_LOCK_DIGEST)
    reported = sbom_package_names(sbom)

    # Adapters that are locked dependencies: catalog licence == fixture determination.
    assert "optuna" in reported
    assert by_id["optuna"]["license"] == determinations["optuna"] == "MIT"
    assert "opik" in reported
    assert by_id["opik"]["license"] == determinations["opik"] == "Apache-2.0"
    # Adapters outside the lock are not claimed by the SBOM licence audit.
    for candidate_id in (
        "strands",
        "harness2",
        "autoharness",
        "airbnb-aho",
        "cisco-fapo",
    ):
        assert candidate_id not in reported


def test_permitted_loopback_destination_is_redacted() -> None:
    client = RecordingClient()
    policy = TelemetryDestinationPolicy.local_only()
    sink = OpikEventSink(
        client=client, host="http://127.0.0.1:9", destination_policy=policy
    )

    assert sink.append(_event()) is True
    transmitted = json.dumps(client.calls)
    assert CANARY_SECRET not in transmitted
    assert "[REDACTED]" in transmitted
    payload = client.calls[0]["input"]["payload"]
    assert payload["api_key"] == "[REDACTED]"
    assert payload["nested"]["password"] == "[REDACTED]"
    assert payload["nested"]["token"] == "[REDACTED]"
    assert payload["value"] == 1


def test_unauthorized_destination_is_refused_with_zero_communications(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests_seen: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def _handle(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            if length:
                self.rfile.read(length)
            requests_seen.append((self.command, self.path))
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        do_GET = _handle
        do_POST = _handle
        do_PATCH = _handle

        def log_message(self, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:

        def _no_communication(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("network communication attempted outside the permit")

        monkeypatch.setattr(socket, "socket", _no_communication)
        monkeypatch.setattr(socket, "create_connection", _no_communication)

        client = RecordingClient()
        policy = TelemetryDestinationPolicy.local_only()
        sink = OpikEventSink(
            client=client,
            host="https://telemetry.example.com",
            destination_policy=policy,
        )
        with pytest.raises(TelemetryError, match="refused"):
            sink.append(_event())
        with pytest.raises(TelemetryError, match="refused"):
            sink.flush()
        # Zero communications: fake client untouched, canary server hit 0 times,
        # and no socket could even be constructed during the attempt.
        assert client.calls == []
        assert requests_seen == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_secret_values_never_appear_in_outputs_or_evidence() -> None:
    sbom = sbom_from_lock(_load_lock(), RECORDED_LOCK_DIGEST)
    audit = audit_sbom(sbom, _load_fixture_db(), now=NOW)
    licences = license_audit(
        sbom_package_names(sbom),
        _load_fixture_db()["license_determinations"],
    )
    client = RecordingClient()
    sink = OpikEventSink(
        client=client,
        host="http://127.0.0.1:9",
        destination_policy=TelemetryDestinationPolicy.local_only(),
    )
    assert sink.append(_event()) is True

    blob = "\n".join(
        [
            json.dumps(sbom, sort_keys=True),
            json.dumps(asdict(audit), sort_keys=True),
            json.dumps([asdict(finding) for finding in licences], sort_keys=True),
            json.dumps(client.calls),
        ]
    )
    assert CANARY_SECRET not in blob
    assert "[REDACTED]" in blob
