"""Watchdog CLI, limited to the intentional-stop path so no service is started."""

import json

from optimizer_platform.interfaces.cli.main import main


def _config(tmp_path):
    path = tmp_path / "watch.json"
    path.write_text(json.dumps({
        "state_dir": str(tmp_path / "state"),
        "targets": [{
            "name": "router",
            "health_url": "http://127.0.0.1:1/health",
            "start_command": ["systemctl", "--user", "start", "opencode-llama-swap.service"],
        }],
    }))
    return str(path)


def test_intentional_stop_suppresses_restart(tmp_path, capsys):
    config = _config(tmp_path)
    assert main(["model-server", "watch-stop", "--config", config, "--name", "router"]) == 0
    capsys.readouterr()
    assert main(["model-server", "watch", "--config", config, "--once"]) == 0
    assert json.loads(capsys.readouterr().out) == {"pass": {"router": "intentional_stop"}}


def test_resume_clears_the_marker(tmp_path, capsys):
    config = _config(tmp_path)
    main(["model-server", "watch-stop", "--config", config, "--name", "router"])
    assert main(["model-server", "watch-resume", "--config", config, "--name", "router"]) == 0
    assert not (tmp_path / "state" / "intent" / "router.stop").exists()
