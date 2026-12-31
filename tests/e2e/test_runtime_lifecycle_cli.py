"""Runtime CLI e2e on fakes: no systemd, no GPU, deterministic (Task 9)."""

import json

import optimizer_platform.interfaces.cli.main as cli_main
from optimizer_platform.interfaces.cli.main import main


class FakeWorkers:
    def __init__(self) -> None:
        self.active: set[str] = set()
        self.starts: list[str] = []
        self.stops: list[str] = []

    def start(self, unit: str) -> None:
        self.starts.append(unit)
        self.active.add(unit)

    def stop(self, unit: str) -> None:
        self.stops.append(unit)
        self.active.discard(unit)

    def is_active(self, unit: str) -> bool:
        return unit in self.active


def _setup(tmp_path, monkeypatch):
    workers = FakeWorkers()
    monkeypatch.setattr(cli_main, "_build_workers", lambda cfg: workers)
    config = tmp_path / "runtime.json"
    config.write_text(
        json.dumps(
            {
                "state_dir": str(tmp_path / "state"),
                "gpu_budget_mib": 16384,
                "models": [
                    {"name": "qwen4", "sha256": "a" * 64, "vram_mib": 8192, "startup_timeout_seconds": 60.0},
                    {"name": "qwen4-v2", "sha256": "b" * 64, "vram_mib": 8192, "startup_timeout_seconds": 60.0},
                ],
            }
        ),
        encoding="utf-8",
    )
    return str(config), workers


def test_cli_status_absent(tmp_path, monkeypatch, capsys):
    config, _ = _setup(tmp_path, monkeypatch)
    assert main(["runtime", "status", "--config", config]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["phase"] == "stopped"
    assert payload["resident_model"] is None


def test_cli_ensure_then_stop(tmp_path, monkeypatch, capsys):
    config, workers = _setup(tmp_path, monkeypatch)
    assert main(["runtime", "ensure", "--config", config, "--model", "qwen4"]) == 0
    capsys.readouterr()
    assert workers.active == {"model-worker@qwen4.service"}
    assert main(["runtime", "status", "--config", config]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["resident_model"] == "qwen4"
    assert status["phase"] == "ready"
    assert main(["runtime", "stop", "--config", config, "--model", "qwen4"]) == 0
    capsys.readouterr()
    assert workers.active == set()
    assert main(["runtime", "status", "--config", config]) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "stopped"


def test_cli_ensure_unknown_model_fails(tmp_path, monkeypatch, capsys):
    config, workers = _setup(tmp_path, monkeypatch)
    assert main(["runtime", "ensure", "--config", config, "--model", "ghost"]) == 1
    assert json.loads(capsys.readouterr().out)["error"]
    assert workers.starts == []


def test_cli_switch_without_approval_fails(tmp_path, monkeypatch, capsys):
    config, workers = _setup(tmp_path, monkeypatch)
    main(["runtime", "ensure", "--config", config, "--model", "qwen4"])
    capsys.readouterr()
    assert main(["runtime", "switch", "--config", config, "--to", "qwen4-v2"]) == 1
    payload = json.loads(capsys.readouterr().out)
    assert "approval" in payload["error"] or "transition" in payload["error"].lower()
    assert workers.active == {"model-worker@qwen4.service"}


def test_cli_recover_after_crash(tmp_path, monkeypatch, capsys):
    config, workers = _setup(tmp_path, monkeypatch)
    main(["runtime", "ensure", "--config", config, "--model", "qwen4"])
    capsys.readouterr()
    workers.active.clear()  # worker died without the supervisor
    assert main(["runtime", "recover", "--config", config]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["orphan_units"] == ["model-worker@qwen4.service"]
    assert main(["runtime", "status", "--config", config]) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "stopped"


def test_cli_audit_records_lifecycle(tmp_path, monkeypatch, capsys):
    config, _ = _setup(tmp_path, monkeypatch)
    main(["runtime", "ensure", "--config", config, "--model", "qwen4"])
    main(["runtime", "stop", "--config", config, "--model", "qwen4"])
    capsys.readouterr()
    assert main(["runtime", "audit", "--config", config, "--tail", "10"]) == 0
    events = json.loads(capsys.readouterr().out)["events"]
    kinds = [e["kind"] for e in events]
    assert "ensure_model" in kinds and "stop_model" in kinds


def test_cli_ensure_records_domain_event_journal(tmp_path, monkeypatch, capsys):
    """Traceability: lifecycle commands append spec domain events to the
    append-only journal (corrupt-on-read is covered in unit tests)."""
    config, _ = _setup(tmp_path, monkeypatch)
    main(["runtime", "ensure", "--config", config, "--model", "qwen4"])
    capsys.readouterr()
    journal = tmp_path / "state" / "audit-journal.jsonl"
    assert journal.exists()
    import json as _json

    events = [_json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
    kinds = [e["kind"] for e in events]
    assert "ModelStartRequested" in kinds
    assert all(e.get("event_id") and e.get("correlation_id") for e in events)
