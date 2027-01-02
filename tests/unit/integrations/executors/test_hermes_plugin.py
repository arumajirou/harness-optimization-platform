"""Contract tests for the Hermes terminal provider plugin.

Uses a fake PluginContext (the real registration hook is whitelisted in
hermes_cli/plugin_isolation.py; the live-registry proof runs separately
under the hermes venv, see scripts/proof_hermes_provider.py).
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
PLUGIN_INIT = REPO / "plugins/hermes-terminal-adaptive/__init__.py"


def _load_plugin(monkeypatch, tmp_path: Path):
    monkeypatch.setenv(
        "ADAPTIVE_EXECUTOR_TELEMETRY", str(tmp_path / "hermes-tel.jsonl")
    )
    monkeypatch.setenv("ADAPTIVE_EXECUTOR_SRC", str(REPO / "src"))
    spec = importlib.util.spec_from_file_location("hermes_adaptive_plugin", PLUGIN_INIT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeContext:
    def __init__(self) -> None:
        self.providers: list[object] = []

    def register_terminal_environment_provider(self, provider: object) -> None:
        self.providers.append(provider)


def test_register_uses_official_hook(tmp_path: Path, monkeypatch):
    module = _load_plugin(monkeypatch, tmp_path)
    ctx = FakeContext()
    module.register(ctx)
    assert len(ctx.providers) == 1
    assert ctx.providers[0].name == "adaptive_executor"
    assert ctx.providers[0].is_available()


def test_environment_execute_protocol(tmp_path: Path, monkeypatch):
    module = _load_plugin(monkeypatch, tmp_path)
    env = module.AdaptiveEnvironment(str(tmp_path), 30)
    result = env.execute("echo hermes-path-ok")
    assert result["returncode"] == 0
    assert "hermes-path-ok" in result["output"]
    # cwd protocol: session cwd reported
    assert env.cwd == str(tmp_path)
    # telemetry record with correlation id, consumer hermes, no raw output
    records = [
        json.loads(line)
        for line in (tmp_path / "hermes-tel.jsonl").read_text().splitlines()
        if line.strip()
    ]
    assert len(records) == 1
    record = records[0]
    assert record["consumer"] == "hermes"
    assert record["success"] is True
    assert record["correlation_id"]
    blob = json.dumps(record)
    assert "hermes-path-ok" not in blob  # output content never recorded
    env.cleanup()
    assert not Path(env.get_temp_dir()).exists()


def test_execute_exit_code_and_timeout(tmp_path: Path, monkeypatch):
    module = _load_plugin(monkeypatch, tmp_path)
    env = module.AdaptiveEnvironment(str(tmp_path), 30)
    failed = env.execute("exit 3")
    assert failed["returncode"] == 3
    slow = env.execute("sleep 5", timeout=1)
    assert slow["returncode"] == 124 or slow.get("timed_out")
    env.cleanup()