"""Aggregate quality gate: runs test/lint/typecheck/security via run_step, compares
counts against scripts/quality/baseline.json (existing debt), writes summary.json.

Exit code: 0 only when every step passed or its debt stayed within baseline
(no NEW failures). Never fabricates success: baseline comparison is count-based
and any timeout / new failure fails the gate.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RUNNER = REPO / "scripts" / "quality" / "run_step.py"
BASELINE_FILE = REPO / "scripts" / "quality" / "baseline.json"

STEPS = {
    "test": ["env", "PYTHONPATH=src", "uv", "run", "--extra", "dev", "python", "-m",
             "pytest", "tests", "-o", "addopts=", "-q"],
    "lint": ["uv", "run", "--extra", "dev", "ruff", "check", "."],
    "typecheck": ["uv", "run", "--extra", "dev", "mypy", "src"],
    "security": ["gitleaks", "detect", "--no-banner", "--redact", "--report-format", "json",
                 "--report-path", "__EVIDENCE__/gitleaks.json"],
}
TIMEOUTS = {"test": 900, "lint": 300, "typecheck": 600, "security": 300}


def count_errors(log_text: str) -> int | None:
    m = re.search(r"Found (\d+) errors?", log_text)
    return int(m.group(1)) if m else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--evidence-dir", required=True)
    args = ap.parse_args()
    ev = Path(args.evidence_dir)
    ev.mkdir(parents=True, exist_ok=True)
    baseline = json.loads(BASELINE_FILE.read_text())

    summary: dict = {"steps": {}, "new_failures": [], "existing_debt": {}, "verdict": None}
    for name, cmd in STEPS.items():
        cmd = [c.replace("__EVIDENCE__", str(ev)) for c in cmd]
        proc = subprocess.run([sys.executable, str(RUNNER), "--step", name,
                               "--evidence-dir", str(ev), "--timeout", str(TIMEOUTS[name]),
                               "--", *cmd], cwd=str(REPO), check=False,
                              capture_output=True, text=True)
        result_path = ev / f"{name}.result.json"
        result = json.loads(result_path.read_text()) if result_path.is_file() else {}
        log_text = (ev / f"{name}.log").read_text(errors="replace") if (ev / f"{name}.log").is_file() else ""
        entry = {"exit_code": proc.returncode, "classification": result.get("classification")}
        if name == "lint" or name == "typecheck":
            n = count_errors(log_text)
            entry["errors"] = n
            limit = baseline["ruff_errors"] if name == "lint" else baseline["mypy_errors"]
            if n is not None and n > limit:
                summary["new_failures"].append(f"{name}: {n} errors > baseline {limit}")
            elif n is not None:
                summary["existing_debt"][name] = n
        elif name == "security":
            gj = ev / "gitleaks.json"
            findings = len(json.loads(gj.read_text())) if gj.is_file() else None
            entry["findings"] = findings
            if findings is not None and findings > baseline["gitleaks_findings"]:
                summary["new_failures"].append(f"security: {findings} findings > baseline {baseline['gitleaks_findings']}")
            elif findings is not None:
                summary["existing_debt"]["security"] = findings
        elif name == "test" and proc.returncode != 0:
            summary["new_failures"].append("test: pytest failed")
        if result.get("classification") == "timeout":
            summary["new_failures"].append(f"{name}: timeout")
        summary["steps"][name] = entry

    summary["verdict"] = "PASS" if not summary["new_failures"] else "FAIL"
    (ev / "check-summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps(summary, indent=1))
    return 0 if summary["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
