#!/usr/bin/env python3
"""Negative tests for validate_package.py (mission §10).

Copies the package to a temp dir, injects one defect at a time, runs the validator,
and asserts a nonzero exit with a relevant failure message. No new dependencies.
Each case regenerates SHA256SUMS after mutation so the hash check does not mask
the injected defect (except the hash_mismatch case, which mutates without regen).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]  # docs/uatep

BASE_FIX = "find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum"

CASES = [
    ("broken_link",
     "echo '[x](NOPE.md)' >> README.md",
     "broken link"),
    ("duplicate_requirement_id",
     "printf '\\nUTEP-R-DIS-01,dup,dup,dup,dup,UTEP-T-01,dup,ACCEPTANCE_MATRIX.csv#A-DIS-01,DESIGN_ONLY\\n' "
     ">> REQUIREMENT_TRACEABILITY_MATRIX.csv",
     "duplicate requirement_id"),
    ("missing_requirement",
     "grep -v '^UTEP-R-DIS-01,' REQUIREMENT_TRACEABILITY_MATRIX.csv > t && mv t REQUIREMENT_TRACEABILITY_MATRIX.csv",
     "reconciliation mismatch"),
    ("dag_cycle",
     "sed -i 's/^| T-02 | T-01 |/| T-02 | T-15 |/' TASK_DEPENDENCY_DAG.md",
     "DAG cycle"),
    ("missing_dependency",
     "sed -i 's/^| T-02 | T-01 |/| T-02 | T-99 |/' TASK_DEPENDENCY_DAG.md",
     "missing dependency"),
    ("invalid_kpi_record",
     "sed -i 's/verification_status: NOT_RUN/verification_status: MAYBE/' kpi-register.yaml",
     "invalid verification_status"),
    ("kpi_actual_nonnull",
     "python3 -c \"import pathlib;p=pathlib.Path('kpi-register.yaml');"
     "p.write_text(p.read_text().replace('    actual: null','    actual: 42',1))\"",
     "actual must be null"),
    ("hash_mismatch",
     "echo tampered >> PRD.md",
     "hash mismatch"),
    ("bad_status_label",
     "sed -i 's/,DESIGN_ONLY$/,WAT/' REQUIREMENT_TRACEABILITY_MATRIX.csv",
     "not in enum"),
    ("unsupported_claim",
     "echo 'This document proves IMPLEMENTATION VERIFIED end to end.' >> README.md",
     "unsupported verification claim"),
    ("csv_field_count",
     "echo 'A-X,UTEP-R-DIS-01,UTEP-T-01,c,m,e,v,EXTRA,DESIGN_ONLY' >> ACCEPTANCE_MATRIX.csv",
     "fields, header has"),
]


def run_validator(pkg: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(pkg / "validation" / "validate_package.py")],
        capture_output=True, text=True,
    )


def make_tmp() -> Path:
    dst = Path(tempfile.mkdtemp(prefix="uatep-neg-")) / "uatep"
    shutil.copytree(SRC, dst)
    return dst


def main() -> int:
    failed = 0
    for name, mutate, fragment in CASES:
        pkg = make_tmp()
        if name == "hash_mismatch":
            subprocess.run(["bash", "-c", BASE_FIX + " > SHA256SUMS"], cwd=pkg, check=True)
            subprocess.run(["bash", "-c", mutate], cwd=pkg, check=True)
        else:
            subprocess.run(["bash", "-c", mutate], cwd=pkg, check=True)
            subprocess.run(["bash", "-c", BASE_FIX + " > SHA256SUMS"], cwd=pkg, check=True)
        proc = run_validator(pkg)
        ok = proc.returncode != 0 and fragment in proc.stdout
        print(f"{'PASS' if ok else 'FAIL'} {name}: exit={proc.returncode} expect~{fragment!r}")
        if not ok:
            failed += 1
            print(proc.stdout[-800:])
        shutil.rmtree(pkg.parent, ignore_errors=True)
    # positive control: unmutated copy must pass
    pkg = make_tmp()
    subprocess.run(["bash", "-c", BASE_FIX + " > SHA256SUMS"], cwd=pkg, check=True)
    proc = run_validator(pkg)
    ok = proc.returncode == 0
    print(f"{'PASS' if ok else 'FAIL'} positive_control: exit={proc.returncode}")
    if not ok:
        failed += 1
        print(proc.stdout[-1200:])
    shutil.rmtree(pkg.parent, ignore_errors=True)
    print(f"NEGATIVE TESTS: {'PASSED' if failed == 0 else f'FAILED ({failed})'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())