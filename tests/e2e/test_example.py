import os
import subprocess
import sys
from pathlib import Path


def test_fake_experiment_example_runs_without_external_services():
    root = Path(__file__).parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(root / "src")
    completed = subprocess.run(
        [sys.executable, str(root / "examples" / "fake_experiment" / "run.py")],
        cwd=root,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "fake-demo" in completed.stdout or "PASS" in completed.stdout
