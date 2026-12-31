"""J-06 e2e: runtime CLI config migration — legacy configs (without the new
effective-configuration fields) keep working, and alias mappings resolve to
the canonical model through the supervisor. CPU-only, fakes, deterministic."""

import json

import optimizer_platform.interfaces.cli.main as cli_main
from optimizer_platform.interfaces.cli.main import main


class FakeWorkers:
    def __init__(self):
        self.active = set()

    def start(self, unit):
        self.active.add(unit)

    def stop(self, unit):
        self.active.discard(unit)

    def is_active(self, unit):
        return unit in self.active


def _setup(tmp_path, monkeypatch, models, aliases=None):
    workers = FakeWorkers()
    monkeypatch.setattr(cli_main, "_build_workers", lambda cfg: workers)
    tmp_path.mkdir(parents=True, exist_ok=True)
    config = tmp_path / "runtime.json"
    payload = {"state_dir": str(tmp_path / "state"), "gpu_budget_mib": 16384, "models": models}
    if aliases is not None:
        payload["aliases"] = aliases
    config.write_text(json.dumps(payload), encoding="utf-8")
    return str(config), workers


LEGACY_MODEL = {
    "name": "qwen4",
    "sha256": "a" * 64,
    "vram_mib": 8192,
    "startup_timeout_seconds": 60.0,
}


def test_legacy_config_without_new_fields_still_works(tmp_path, monkeypatch, capsys):
    config, _ = _setup(tmp_path, monkeypatch, [LEGACY_MODEL])
    assert main(["runtime", "ensure", "--config", config, "--model", "qwen4"]) == 0
    capsys.readouterr()
    assert main(["runtime", "status", "--config", config]) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "ready"
    assert main(["runtime", "stop", "--config", config, "--model", "qwen4"]) == 0
    capsys.readouterr()
    assert main(["runtime", "status", "--config", config]) == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "stopped"


def test_alias_config_resolves_to_canonical(tmp_path, monkeypatch, capsys):
    models = [
        dict(LEGACY_MODEL),
        {
            "name": "qwen4-turbo",
            "sha256": "a" * 64,
            "vram_mib": 8192,
            "startup_timeout_seconds": 60.0,
            "quantization": "q4",
            "context_tokens": 4096,
            "kv_cache": "fp8",
            "engine_args": ["--batch-size", "4"],
        },
    ]
    config, _ = _setup(tmp_path, monkeypatch, models, aliases={"qwen4-fast": "qwen4"})
    assert main(["runtime", "ensure", "--config", config, "--model", "qwen4-fast"]) == 0
    capsys.readouterr()
    assert main(["runtime", "status", "--config", config]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["resident_model"] == "qwen4"
    assert status["phase"] == "ready"


def test_alias_with_differing_config_rejected_at_load(tmp_path, monkeypatch, capsys):
    models = [
        dict(LEGACY_MODEL),
        {
            "name": "qwen4-lite",
            "sha256": "a" * 64,
            "vram_mib": 8192,
            "startup_timeout_seconds": 60.0,
            "quantization": "q8",  # effective configuration differs from qwen4
        },
    ]
    config, _ = _setup(tmp_path, monkeypatch, models, aliases={"qwen4-lite": "qwen4"})
    assert main(["runtime", "status", "--config", config]) == 2  # invalid config
    payload = json.loads(capsys.readouterr().out)
    assert "effective configuration differs" in payload["error"]