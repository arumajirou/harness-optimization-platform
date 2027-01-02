"""Quality step runner: executes one command, stores a timestamped log, a result JSON
with exit code / sha256 / classification, and propagates the exit code.

Constraints enforced here (see tests/unit/scripts/test_quality_orchestration.py):
- MAX_JOBS <= 8 (no parallel fan-out beyond 8 anywhere in this tooling)
- writes only under --evidence-dir
- timeout yields exit code 124 and classification "timeout"
- never fabricates success: classification mirrors the real exit code
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

MAX_JOBS = 8
GRACE_S = 3.0  # bounded grace between SIGTERM and SIGKILL to a process group
_NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")  # no traversal / separators


def utcnow() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def _terminate_group(proc: subprocess.Popen, pgid: int) -> None:
    """P3.2-06: terminate the owned process group; SIGKILL only within bounded grace."""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=GRACE_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def _count_group(pgid: int, proc_root: str = "/proc") -> int:
    """Bounded scan of /proc for processes still in the given process group.
    Platforms without /proc report 0 remaining (never crash the runner)."""
    if not Path(proc_root).is_dir():
        return 0
    deadline = time.monotonic() + 1.0
    while True:
        n = 0
        for p in Path(proc_root).iterdir():
            if not p.name.isdigit():
                continue
            try:
                fields = p.joinpath("stat").read_text().rsplit(")", 1)[1].split()
                if int(fields[2]) == pgid:
                    n += 1
            except (OSError, IndexError, ValueError):
                continue
        if n == 0 or time.monotonic() >= deadline:
            return n
        time.sleep(0.1)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--step", required=True)
    ap.add_argument("--evidence-dir", required=True)
    ap.add_argument("--timeout", type=int, default=900)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
    if not cmd:
        print("run_step: no command given after --", file=sys.stderr)
        return 2
    if not _NAME_OK.match(args.step):
        print("run_step: invalid step name (path separators / traversal refused)",
              file=sys.stderr)
        return 2

    ev = Path(args.evidence_dir)
    ev.mkdir(parents=True, exist_ok=True)
    log_path = ev / f"{args.step}.log"
    result_path = ev / f"{args.step}.result.json"

    start = utcnow()
    t0 = time.monotonic()
    exit_code: int
    classification: str
    pgid = 0
    descendants = 0
    try:
        with open(log_path, "w", encoding="utf-8", errors="replace") as log:
            log.write(f"# step={args.step} start_utc={start} cmd={' '.join(cmd)} timeout_s={args.timeout}\n")
            log.flush()
            proc = subprocess.Popen(cmd, cwd=str(Path.cwd()), stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)
            pgid = os.getpgid(proc.pid)
            try:
                proc.wait(timeout=args.timeout)
                exit_code = proc.returncode
            except subprocess.TimeoutExpired:
                exit_code = 124
                _terminate_group(proc, pgid)
            descendants = _count_group(pgid)
            log.write(f"# end_utc={utcnow()} exit_code={exit_code}\n")
    except OSError as exc:
        print(f"run_step: cannot start command: {exc}", file=sys.stderr)
        return 2

    duration = round(time.monotonic() - t0, 3)
    log_sha = hashlib.sha256(log_path.read_bytes()).hexdigest()
    if exit_code == 124:
        classification = "timeout"
    elif exit_code == 0:
        classification = "pass"
    else:
        classification = "fail"
    result = {
        "step": args.step,
        "cmd": cmd,
        "start_utc": start,
        "end_utc": utcnow(),
        "duration_s": duration,
        "timeout_s": args.timeout,
        "exit_code": exit_code,
        "log": str(log_path),
        "log_sha256": log_sha,
        "classification": classification,
        "process_group": pgid,
        "descendants_remaining": descendants,
    }
    result_path.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(f"[run_step] {args.step}: {classification} exit={exit_code} {duration}s log={log_path.name}")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
