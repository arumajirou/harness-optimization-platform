#!/usr/bin/env python3
"""F04 (Issue #18): independent development verification runner.

Runs each gate as an independent subprocess — pytest, ruff lint, mypy
typecheck, documentation artifact collation, uv.lock digest drift — records
every raw exit value plus a verdict in a machine-readable JSON evidence file,
and exits non-zero when any check fails.  A skip never counts as PASS: with
``--require-no-skip`` any skipped test fails the pytest check even when pytest
itself exits 0 (importorskip would otherwise hide a missing required SDK).

Typical repo run (see docs/implementation/DEV_VERIFY.md)::

    PYTHONPATH=src python3 scripts/dev_verify.py \
        --project-root . --evidence var/runs/<run>/dev-verify.json \
        --ruff ruff --mypy mypy

Tool paths may be given explicitly (pinned CI/runner convention); otherwise
they are discovered on PATH.  A missing tool is a check failure, never a skip.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

CHECK_NAMES = ("pytest", "lint", "typecheck", "artifact", "lock")
_SKIPPED_RE = re.compile(r"(\d+)\s+skipped")
_OUTPUT_TAIL_CHARS = 2000


def _sha256_file(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tool(command: list[str]) -> tuple[list[str], str | None]:
    """Return ``(command, error)``; error is set when the tool binary is absent."""
    if command and not Path(command[0]).exists() and command[0] == Path(command[0]).name:
        from shutil import which

        if which(command[0]) is None:
            return command, f"tool not found on PATH: {command[0]}"
    elif command and not Path(command[0]).exists():
        return command, f"tool not found: {command[0]}"
    return command, None


def _run_check(
    name: str,
    command: list[str],
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: int = 300,
) -> dict[str, Any]:
    started = time.monotonic()
    entry: dict[str, Any] = {
        "command": command,
        "duration_s": 0.0,
        "output_tail": "",
    }
    missing = _tool(command)[1]
    if missing is not None:
        entry["exit_code"] = 127
        entry["verdict"] = "fail"
        entry["output_tail"] = missing
        entry["duration_s"] = round(time.monotonic() - started, 3)
        return entry
    try:
        proc = subprocess.run(
            command,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        exit_code: int = proc.returncode
        output = (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        exit_code = 124
        output = f"timeout after {timeout}s: {' '.join(command)}"
    entry["exit_code"] = exit_code
    entry["verdict"] = "pass" if exit_code == 0 else "fail"
    entry["output_tail"] = output[-_OUTPUT_TAIL_CHARS:]
    entry["duration_s"] = round(time.monotonic() - started, 3)
    return entry


def _pytest_check(
    python: str,
    targets: list[str],
    cwd: Path,
    require_no_skip: bool,
) -> dict[str, Any]:
    env = dict(os.environ)
    src = cwd / "src"
    if src.is_dir():
        env["PYTHONPATH"] = (
            f"{src}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else str(src)
        )
    command = [python, "-m", "pytest", *targets, "-o", "addopts=", "-q"]
    entry = _run_check("pytest", command, cwd, env=env, timeout=900)
    entry["raw_exit_code"] = entry["exit_code"]
    match = _SKIPPED_RE.search(entry["output_tail"])
    skipped = int(match.group(1)) if match else 0
    entry["skipped"] = skipped
    if entry["verdict"] == "pass" and require_no_skip and skipped > 0:
        # skip != PASS: a required-SDK job must not hide skips as success.
        entry["verdict"] = "fail"
        entry["output_tail"] += f"\nrequire-no-skip: {skipped} skipped test(s)"
    return entry


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--ruff", default="ruff")
    parser.add_argument("--mypy", default="mypy")
    parser.add_argument("--pytest-targets", nargs="+", default=["tests"])
    parser.add_argument("--lint-targets", nargs="+", default=None)
    parser.add_argument("--typecheck-targets", nargs="+", default=None)
    parser.add_argument("--artifact-command", default=None)
    parser.add_argument("--lock", default=None)
    parser.add_argument("--lock-expected-digest", default=None)
    parser.add_argument("--require-no-skip", action="store_true")
    parser.add_argument("--only", default=None, help="comma-separated subset of checks")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    root = Path(args.project_root).resolve()
    selected = set(args.only.split(",")) if args.only else set(CHECK_NAMES)
    unknown = selected - set(CHECK_NAMES)
    if unknown:
        print(f"dev_verify: unknown --only check(s): {sorted(unknown)}", file=sys.stderr)
        return 2

    lock_path = Path(args.lock) if args.lock else root / "uv.lock"
    digest_before = _sha256_file(lock_path)

    checks: dict[str, Any] = {}
    if "pytest" in selected:
        checks["pytest"] = _pytest_check(
            args.python, args.pytest_targets, root, args.require_no_skip
        )
    if "lint" in selected:
        lint_targets = args.lint_targets if args.lint_targets else ["src", "tests"]
        checks["lint"] = _run_check("lint", [args.ruff, "check", *lint_targets], root)
    if "typecheck" in selected:
        typecheck_targets = args.typecheck_targets if args.typecheck_targets else None
        command = [args.mypy, *(typecheck_targets or [])]
        checks["typecheck"] = _run_check("typecheck", command, root)
    if "artifact" in selected:
        if args.artifact_command:
            artifact_cmd = shlex.split(args.artifact_command)
        else:
            artifact_cmd = [args.python, str(root / "scripts" / "check_docs.py")]
        checks["artifact"] = _run_check("artifact", artifact_cmd, root)

    if "lock" in selected:
        digest_after = _sha256_file(lock_path)
        expected = args.lock_expected_digest
        drift = digest_before != digest_after
        mismatch = expected is not None and digest_before != expected
        absent = digest_before is None
        lock_ok = not (drift or mismatch or absent)
        checks["lock"] = {
            "command": ["sha256", str(lock_path)],
            "path": str(lock_path),
            "digest_before": digest_before,
            "digest_after": digest_after,
            "expected_digest": expected,
            "exit_code": 0 if lock_ok else 1,
            "verdict": "pass" if lock_ok else "fail",
            "output_tail": (
                "lock file absent"
                if absent
                else "drift during run"
                if drift
                else "digest != expected"
                if mismatch
                else f"stable {digest_before}"
            ),
            "duration_s": 0.0,
        }

    overall = 0 if all(entry["verdict"] == "pass" for entry in checks.values()) else 1
    evidence = {
        "project_root": str(root),
        "python": args.python,
        "python_version": sys.version.split()[0],
        "checks": checks,
        "overall_exit": overall,
    }
    evidence_path = Path(args.evidence)
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = evidence_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, evidence_path)

    for name in CHECK_NAMES:
        if name in checks:
            entry = checks[name]
            print(f"{name}: {entry['verdict']} (exit {entry['exit_code']})")
    print(f"overall_exit: {overall}")
    print(f"evidence: {evidence_path}")
    return overall


if __name__ == "__main__":
    sys.exit(main())