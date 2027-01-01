#!/usr/bin/env python3
"""Writer lock for shared config files (V2 Task 4, V5 §2.2 repair): single
writer, refusal of concurrent writers, acquisition timeout, stale detection by
DEAD PID only (a live owner never loses its lock because of age), PID-reuse
detection via /proc start identity, inode-checked reclaim (no unlink race),
corrupt-lock refusal with manual recovery, ownership-verified release, and
optional append-only acquisition/release evidence.

Usage:
  writer_lock.py acquire --name pyproject --lock-dir DIR [--timeout S] [--record]
                         [--hash-file F] [--hold]
  writer_lock.py release --name pyproject --lock-dir DIR [--record]
  writer_lock.py status  --name pyproject --lock-dir DIR

Recovery after abnormal exit: `status` shows pid_alive; only a DEAD pid may be
reclaimed automatically (acquire reclaims it). A corrupt lock is never deleted
automatically — verify out-of-band, then remove the file manually. Never
delete a lock whose PID is alive, regardless of age.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

STALE_MAX_AGE_S = 3600  # informational only; age never reclaims a live owner


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _proc_start_ticks(pid: int) -> int | None:
    """Process start identity (/proc stat field 22); None if unavailable."""
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
        return int(data.rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def _lock_path(lock_dir: Path, name: str) -> Path:
    return lock_dir / f"{name}.lock"


def _read(lock: Path) -> dict | None:
    try:
        return json.loads(lock.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def _evidence(lock_dir: Path, op: str, name: str, rc: int) -> None:
    path = lock_dir / "writer_lock_evidence.jsonl"
    line = json.dumps({"ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "op": op, "name": name, "pid": os.getpid(), "rc": rc})
    try:
        with path.open("a") as fh:
            fh.write(line + "\n")
    except OSError:
        pass  # evidence must never break the lock protocol


def _is_stale(meta: dict) -> bool:
    """Stale == holder PID is dead, or the PID was reused (start identity
    mismatch). A live owner with matching identity is NEVER stale, however old
    the lock is."""
    pid = meta.get("pid", -1)
    if not _pid_alive(pid):
        return True
    recorded = meta.get("proc_start_ticks")
    current = _proc_start_ticks(pid)
    # PID reuse: the recorded owner no longer exists
    return recorded is not None and current is not None and recorded != current


def acquire(name: str, lock_dir: Path, timeout: float, record: bool,
            hash_file: str | None) -> int:
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = _lock_path(lock_dir, name)
    deadline = time.monotonic() + timeout
    while True:
        try:
            inode = lock.stat().st_ino
        except FileNotFoundError:
            inode = None
        if inode is None:
            meta = {"pid": os.getpid(), "host": os.uname().nodename,
                    "start_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
            ticks = _proc_start_ticks(os.getpid())
            if ticks is not None:
                meta["proc_start_ticks"] = ticks
            if hash_file:
                h = hashlib.sha256(Path(hash_file).read_bytes()).hexdigest()
                meta["sha256_before"] = h
            try:
                fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
                with os.fdopen(fd, "w") as fh:
                    json.dump(meta, fh)
            except FileExistsError:
                pass  # someone won the race; re-loop below
            else:
                print(f"ACQUIRED {lock}", flush=True)
                if hash_file:
                    print(f"sha256_before {meta['sha256_before']}", flush=True)
                if record:
                    _evidence(lock_dir, "acquire", name, 0)
                return 0
        else:
            meta = _read(lock)
            if meta is None:
                # Corrupt: owner identity unknown. Never auto-delete; refuse.
                print(f"CORRUPT_LOCK {lock} — manual recovery required "
                      f"(verify out-of-band, then remove the file)", file=sys.stderr)
            elif _is_stale(meta):
                # Inode-checked reclaim: only unlink if the file we inspected
                # is still the file on disk (avoids deleting a fresh lock).
                try:
                    if lock.stat().st_ino == inode:
                        lock.unlink()
                        print(f"RECLAIMED_STALE {lock} (dead pid or pid reuse)",
                              file=sys.stderr)
                        continue
                except FileNotFoundError:
                    continue
            else:
                age_h = _lock_age(meta) / 3600.0
                print(f"REFUSED lock held by pid={meta.get('pid')} since "
                      f"{meta.get('start_utc')} (age {age_h:.1f}h — age alone "
                      f"never reclaims a live owner)", file=sys.stderr)
        if time.monotonic() >= deadline:
            print("REFUSED timeout", file=sys.stderr)
            if record:
                _evidence(lock_dir, "acquire", name, 1)
            return 1
        time.sleep(0.2)


def _lock_age(meta: dict) -> float:
    try:
        started = datetime.strptime(meta["start_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        return (datetime.now(UTC) - started).total_seconds()
    except (KeyError, ValueError):
        return 0.0


def release(name: str, lock_dir: Path, record: bool = False) -> int:
    lock = _lock_path(lock_dir, name)
    if not lock.exists():
        print(f"NOT_HELD {lock}", file=sys.stderr)
        return 1
    meta = _read(lock) or {}
    if meta.get("pid") == os.getpid():
        lock.unlink()
        print(f"RELEASED {lock}")
        if record:
            _evidence(lock_dir, "release", name, 0)
        return 0
    if not _pid_alive(meta.get("pid", -1)):
        lock.unlink()
        print(f"RELEASED_STALE (holder pid={meta.get('pid')} dead)", file=sys.stderr)
        if record:
            _evidence(lock_dir, "release", name, 0)
        return 0
    print(f"NOT_OWNER (holder pid={meta.get('pid')})", file=sys.stderr)
    return 1


def status(name: str, lock_dir: Path) -> int:
    lock = _lock_path(lock_dir, name)
    if not lock.exists():
        print(json.dumps({"held": False}))
        return 0
    meta = _read(lock) or {}
    meta["held"] = True
    pid = meta.get("pid", -1)
    meta["pid_alive"] = _pid_alive(pid)
    meta["stale"] = _is_stale(meta) if meta else True
    meta["age_hours"] = round(_lock_age(meta) / 3600.0, 2) if meta else None
    print(json.dumps(meta))
    return 0


def run_scoped(name: str, lock_dir: Path, timeout: float, cmd_timeout: float | None,
               cmd: list, record: bool) -> int:
    """P3.2-03: acquire, run the protected command in-process (owner stays alive
    for the whole operation), then release. Signals and cmd timeouts release too."""
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("run_scoped: command required after --", file=sys.stderr)
        return 2
    rc = acquire(name, lock_dir, timeout, record, None)
    if rc != 0:
        return rc

    def _on_signal(signum, frame):
        raise SystemExit(143 if signum == signal.SIGTERM else 130)

    old_term = signal.signal(signal.SIGTERM, _on_signal)
    old_int = signal.signal(signal.SIGINT, _on_signal)
    try:
        if cmd_timeout:
            try:
                proc = subprocess.run(cmd, timeout=cmd_timeout, check=False)
                rc = proc.returncode
            except subprocess.TimeoutExpired:
                rc = 124
        else:
            rc = subprocess.run(cmd, check=False).returncode
        return rc
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)
        release(name, lock_dir, record)


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "run":
        # Manual parse: argparse REMAINDER would swallow option-like tokens.
        argv = sys.argv[2:]
        name = None
        lock_dir = None
        timeout = 5.0
        cmd_timeout = None
        record = False
        cmd = []
        i = 0
        while i < len(argv):
            a = argv[i]
            if a == "--":
                cmd = argv[i + 1:]
                break
            if a == "--name" and i + 1 < len(argv):
                name = argv[i + 1]
            elif a == "--lock-dir" and i + 1 < len(argv):
                lock_dir = Path(argv[i + 1])
            elif a == "--timeout" and i + 1 < len(argv):
                timeout = float(argv[i + 1])
            elif a == "--cmd-timeout" and i + 1 < len(argv):
                cmd_timeout = float(argv[i + 1])
            elif a == "--record":
                record = True
            else:
                print(f"run: unknown argument {a}", file=sys.stderr)
                return 2
            i += 2
        if not name or lock_dir is None:
            print("run: --name and --lock-dir required", file=sys.stderr)
            return 2
        return run_scoped(name, lock_dir, timeout, cmd_timeout, cmd, record)
    ap = argparse.ArgumentParser()
    ap.add_argument("op", choices=["acquire", "release", "status"])
    ap.add_argument("--name", required=True)
    ap.add_argument("--lock-dir", required=True, type=Path)
    ap.add_argument("--timeout", type=float, default=5.0)
    ap.add_argument("--record", action="store_true")
    ap.add_argument("--hold", action="store_true", help="after acquire, stay alive until killed")
    ap.add_argument("--hash-file")
    args = ap.parse_args()
    if args.op == "acquire":
        rc = acquire(args.name, args.lock_dir, args.timeout, args.record, args.hash_file)
        if rc == 0 and args.hold:
            try:
                while True:
                    time.sleep(0.5)
            except KeyboardInterrupt:
                pass
        return rc
    if args.op == "release":
        return release(args.name, args.lock_dir, args.record)
    return status(args.name, args.lock_dir)


if __name__ == "__main__":
    sys.exit(main())
