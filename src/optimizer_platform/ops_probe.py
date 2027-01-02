"""Deterministic CPU task probe for supervisor E2E tests.

Invoked through the argv-only allowlist (``python3 -m optimizer_platform.ops_probe``);
shell metacharacters are never needed, so RP-03/A-03 command hardening stays intact.
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path


def main(argv: list[str]) -> int:
    action, path = argv[1], Path(argv[2])
    if action == "touch":
        path.write_text("x")
    elif action == "flood":
        n = int(argv[3])
        sys.stdout.write("x" * n)
        sys.stdout.flush()
    elif action == "fail_once":
        if path.exists():
            return 0
        path.write_text("1")
        return 1
    elif action == "sleep30":
        time.sleep(30)
    elif action == "spawn":
        path.write_text(str(os.getpid()))
        time.sleep(30)
    elif action == "ts":
        delay = float(argv[3])
        Path(f"{path}.start").write_text(str(time.time()))
        time.sleep(delay)
        Path(f"{path}.end").write_text(str(time.time()))
    else:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))