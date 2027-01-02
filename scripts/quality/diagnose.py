#!/usr/bin/env python3
"""Failure diagnosis (V3 Task 5): reads the latest check-summary.json under
var/quality/ and classifies new vs existing failures; emits machine-readable
diagnosis. Read-only."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def diagnose(run_dir: Path) -> dict:
    summary = json.loads((run_dir / "check-summary.json").read_text())
    new_failures = summary.get("new_failures", [])
    debt = summary.get("existing_debt", {})
    diagnosis = {
        "run_id": run_dir.name,
        "verdict": summary.get("verdict"),
        "new_failures": new_failures,
        "existing_debt": debt,
        "actions": [],
    }
    if new_failures:
        diagnosis["actions"].append("investigate_new_failures")
    for tool, count in debt.items():
        if count:
            diagnosis["actions"].append(f"review_{tool}_debt({count})")
    diagnosis["actions"].append("gitleaks_findings_require_individual_review")
    return diagnosis


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-dir", type=Path, required=True)
    args = ap.parse_args()
    print(json.dumps(diagnose(args.run_dir), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
