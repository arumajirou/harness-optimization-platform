"""UDEO v2.0 regression guard: Makefile harness conventions.

Guards two evidence-backed fixes (2027-01-02, SHA 2d68dde):
1. test targets must pass an ABSOLUTE PYTHONPATH ($(CURDIR)/src): the F4
   supervisor tests spawn `python3 -m optimizer_platform.ops_probe` with
   cwd=run_dir; a relative PYTHONPATH=src breaks that import and yields
   STOP_STAGNATION (measured: 2 failed with relative, 0 failed with absolute).
2. test-parallel exists and respects the MAX_JOBS<=8 fan-out policy.
"""
from __future__ import annotations

import re
from pathlib import Path

MAKEFILE = Path(__file__).resolve().parents[3] / "Makefile"


def _read() -> str:
    return MAKEFILE.read_text(encoding="utf-8")


def test_test_targets_use_absolute_pythonpath():
    text = _read()
    # every pytest invocation through the runner must carry $(CURDIR)/src
    offenders = [
        line for line in text.splitlines()
        if "pytest tests" in line and "PYTHONPATH=src " in line
    ]
    assert offenders == [], f"relative PYTHONPATH breaks subprocess probes: {offenders}"


def test_parallel_target_exists_and_capped_at_8():
    text = _read()
    assert "test-parallel:" in text, "test-parallel target missing"
    m = re.search(r"test-parallel:\n(.+)", text)
    assert m, "test-parallel recipe missing"
    recipe = m.group(1)
    assert "-n 8" in recipe or "-n $(JOBS)" in recipe, "parallel target must pin fan-out"
    nums = [int(x) for x in re.findall(r"-n (\d+)", recipe)]
    assert all(n <= 8 for n in nums), f"fan-out exceeds MAX_JOBS=8: {nums}"
    assert "--dist" in recipe, "parallel target must pin a dist mode"