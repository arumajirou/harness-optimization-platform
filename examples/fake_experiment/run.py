"""Reproducible fake end-to-end example.

The CLI's ``fake-demo`` covers promotion, restart recovery, regression
rejection, insufficient-evidence hold, two optimizer adapters, and rollback
against a temporary SQLite database.  No external API or model download is used.

Run:  PYTHONPATH=src python3 examples/fake_experiment/run.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from optimizer_platform.interfaces.cli.main import main


def main_example() -> int:
    with tempfile.TemporaryDirectory() as directory:
        db = ["--db", str(Path(directory) / "example.sqlite")]
        code = main(db + ["fake-demo"])
        if code == 0:
            print("fake E2E example: PASS (promotion, restart, rejection, hold, rollback)")
        return code


if __name__ == "__main__":
    sys.exit(main_example())
