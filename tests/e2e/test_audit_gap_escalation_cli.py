"""J-04 e2e: audit write failures on critical lifecycle ops are surfaced in
CLI output while lifecycle control flow stays fail-open (policy ADR-RH-005)."""

import json

import optimizer_platform.interfaces.cli.main as cli_main
from optimizer_platform.interfaces.cli.main import main


class FakeWorkers:
    def __init__(self) -> None:
        self.active: set[str] = set()

    def start(self, unit: str) -> None:
        self.active.add(unit)

    def stop(self, unit: str) -> None:
        self.active.discard(unit)

    def is_active(self, unit: str) -> bool:
        return unit in self.active


def _setup_blocked_audit(tmp_path, monkeypatch):
    workers = FakeWorkers()
    monkeypatch.setattr(cli_main, "_build_workers", lambda cfg: workers)
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory", encoding="utf-8")
    config = tmp_path / "runtime.json"
    config.write_text(
        json.dumps(
            {
                "state_dir": str(tmp_path / "state"),
                "gpu_budget_mib": 16384,
                "audit": str(blocker / "audit.jsonl"),
                "journal": str(blocker / "journal.jsonl"),
                "models": [
                    {
                        "name": "qwen4",
                        "sha256": "a" * 64,
                        "vram_mib": 8192,
                        "startup_timeout_seconds": 60.0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return str(config), workers


def test_stop_surfaces_audit_gap_and_lifecycle_still_succeeds(
    tmp_path, monkeypatch, capsys
):
    config, workers = _setup_blocked_audit(tmp_path, monkeypatch)
    assert main(["runtime", "ensure", "--config", config, "--model", "qwen4"]) == 0
    capsys.readouterr()
    assert main(["runtime", "stop", "--config", config, "--model", "qwen4"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["model"] == "qwen4"
    assert workers.active == set()  # lifecycle unaffected (fail-open)
    gaps = payload["audit_gaps"]
    assert gaps["auditor"]["write_failures"] >= 1
    assert gaps["auditor"]["critical_gaps_total"] >= 1
    kinds = {g["kind"] for g in gaps["auditor"]["critical_gaps"]}
    assert "stop_model" in kinds
    assert gaps["journal"]["write_failures"] >= 1
    jkinds = {g["kind"] for g in gaps["journal"]["critical_gaps"]}
    assert "ModelStopRequested" in jkinds


def test_audit_command_includes_critical_gaps_key(tmp_path, monkeypatch, capsys):
    config, _ = _setup_blocked_audit(tmp_path, monkeypatch)
    assert main(["runtime", "audit", "--config", config]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["write_failures"] == 0
    assert payload["critical_gaps"] == []
