#!/usr/bin/env python3
"""Writer lock for shared config files (V2 Task 4, V5 §2.2 repair, Phase 3.3 RC4/RC5).

Protocol (Phase 3.3 hardening):
- Mutual exclusion via an flock critical section on the lock file; the lock
  file is NEVER unlinked by any operation, so no operation can delete another
  owner's lock (ownership changes are content rewrites under the flock).
- A live owner keeps its lock regardless of age; dead-PID / PID-reuse locks
  are reclaimed by rewriting content under the flock (RECLAIMED_STALE).
- Corrupt metadata is refused, never deleted (manual recovery).
- `run` mode keeps the owner process alive for the whole protected command in
  an owned process group; timeouts and SIGTERM/SIGINT terminate the group and
  verify no descendants remain BEFORE releasing (bounded grace).
- Release by a non-owner is refused (NOT_OWNER); release of a dead owner is
  allowed (RELEASED_STALE).
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

GRACE_S = 3.0
_NAME_OK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _proc_start_ticks(pid: int) -> int | None:
    try:
        data = Path(f"/proc/{pid}/stat").read_text()
        return int(data.rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def _count_group(pgid: int, proc_root: str = "/proc") -> int:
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
                if fields[0] == "Z":
                    continue  # zombies are dead; they must not block reclamation
                if int(fields[2]) == pgid:
                    n += 1
            except (OSError, IndexError, ValueError):
                continue
        if n == 0 or time.monotonic() >= deadline:
            return n
        time.sleep(0.1)


def _terminate_group(proc: subprocess.Popen, pgid: int) -> None:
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


def _mark_quarantined(name: str, lock_dir: Path, pgid: int) -> None:
    """F03: persist quarantine state so later acquires/releases see it."""
    lock = _lock_path(lock_dir, name)
    try:
        fd = os.open(str(lock), os.O_RDWR)
    except OSError:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        meta = _read_content(fd) or {}
        meta.update({"quarantined": True, "pgid": pgid,
                     "quarantine_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")})
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(meta).encode())
        os.fsync(fd)
    except (OSError, ValueError):
        pass
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def _lock_path(lock_dir: Path, name: str) -> Path:
    return lock_dir / f"{name}.lock"


def _read_content(fd_or_path) -> dict | None:
    try:
        if isinstance(fd_or_path, int):
            os.lseek(fd_or_path, 0, os.SEEK_SET)
            text = os.read(fd_or_path, 65536).decode(errors="replace")
        elif hasattr(fd_or_path, "read_text"):
            text = fd_or_path.read_text()
        else:
            text = Path(fd_or_path).read_text()
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, OSError):
        return None


def _is_stale(meta: dict) -> bool:
    # F03: a quarantined lock is never reclaimed merely because the owner pid
    # vanished; while its descendants live, it is not stale.
    if meta.get("quarantined"):
        pgid = int(meta.get("pgid", 0) or 0)
        if pgid and _count_group(pgid) > 0:
            return False
    pid = meta.get("pid", -1)
    if not _pid_alive(pid):
        return True
    recorded = meta.get("proc_start_ticks")
    current = _proc_start_ticks(pid)
    return recorded is not None and current is not None and recorded != current


def _evidence(lock_dir: Path, op: str, name: str, rc: int) -> None:
    path = lock_dir / "writer_lock_evidence.jsonl"
    line = json.dumps({"ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                       "op": op, "name": name, "pid": os.getpid(), "rc": rc})
    try:
        with path.open("a") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def _claim(fd: int, lock_dir: Path, name: str, hash_file: str | None, note: str | None) -> int:
    meta = {"pid": os.getpid(), "host": os.uname().nodename,
            "start_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    ticks = _proc_start_ticks(os.getpid())
    if ticks is not None:
        meta["proc_start_ticks"] = ticks
    if hash_file:
        meta["sha256_before"] = hashlib.sha256(Path(hash_file).read_bytes()).hexdigest()
    os.lseek(fd, 0, os.SEEK_SET)
    os.ftruncate(fd, 0)
    os.write(fd, json.dumps(meta).encode())
    os.fsync(fd)
    print(f"ACQUIRED {_lock_path(lock_dir, name)}", flush=True)
    if note:
        print(note, file=sys.stderr, flush=True)
    if hash_file:
        print(f"sha256_before {meta['sha256_before']}", flush=True)
    return 0


def acquire(name: str, lock_dir: Path, timeout: float, record: bool,
            hash_file: str | None) -> int:
    if not _NAME_OK.match(name):
        print("acquire: invalid name (path separators / traversal refused)", file=sys.stderr)
        return 2
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = _lock_path(lock_dir, name)
    deadline = time.monotonic() + timeout
    fd = os.open(str(lock), os.O_CREAT | os.O_RDWR, 0o644)
    rc = 1
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                if time.monotonic() >= deadline:
                    print("REFUSED timeout", file=sys.stderr)
                    if record:
                        _evidence(lock_dir, "acquire", name, 1)
                    return 1
                time.sleep(0.1)
                continue
            # under the flock: inspect and claim or refuse
            os.lseek(fd, 0, os.SEEK_SET)
            text = os.read(fd, 65536).decode(errors="replace")
            os.lseek(fd, 0, os.SEEK_SET)
            meta = None
            if text.strip():
                try:
                    meta = json.loads(text)
                    if not isinstance(meta, dict):
                        meta = None
                except json.JSONDecodeError:
                    meta = None
            if meta is None and text.strip():
                print(f"CORRUPT_LOCK {lock} — manual recovery required "
                      f"(verify out-of-band, then remove the file)", file=sys.stderr)
                if record:
                    _evidence(lock_dir, "acquire", name, 1)
                return 1
            if not text.strip() or meta.get("released"):
                rc = _claim(fd, lock_dir, name, hash_file,
                            "RECLAIMED_RELEASED" if text.strip() else None)
                break
            # F03: refuse acquisition while a quarantined lock's descendants live.
            if meta is not None and meta.get("quarantined"):
                pgid = int(meta.get("pgid", 0) or 0)
                if pgid and _count_group(pgid) > 0:
                    print(f"REFUSED quarantined lock {lock}: descendant(s) still "
                          f"live in group {pgid}", file=sys.stderr)
                    if record:
                        _evidence(lock_dir, "acquire", name, 1)
                    return 1
                # group drained: fall through to the stale/reclaim path.
            if _is_stale(meta):
                rc = _claim(fd, lock_dir, name, hash_file,
                            "RECLAIMED_STALE (dead pid or pid reuse)")
                break
            age_h = _lock_age(meta) / 3600.0
            print(f"REFUSED lock held by pid={meta.get('pid')} since "
                  f"{meta.get('start_utc')} (age {age_h:.1f}h — age alone never "
                  f"reclaims a live owner)", file=sys.stderr)
            if time.monotonic() >= deadline:
                print("REFUSED timeout", file=sys.stderr)
                if record:
                    _evidence(lock_dir, "acquire", name, 1)
                return 1
            fcntl.flock(fd, fcntl.LOCK_UN)
            time.sleep(0.2)
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)
    if record:
        _evidence(lock_dir, "acquire", name, 0)
    return rc


def _lock_age(meta: dict) -> float:
    try:
        started = datetime.strptime(meta["start_utc"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        return (datetime.now(UTC) - started).total_seconds()
    except (KeyError, ValueError):
        return 0.0


def _release(name: str, lock_dir: Path, record: bool, stale_ok: bool) -> int:
    lock = _lock_path(lock_dir, name)
    if not lock.exists():
        print(f"NOT_HELD {lock}", file=sys.stderr)
        return 1
    fd = os.open(str(lock), os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.lseek(fd, 0, os.SEEK_SET)
        text = os.read(fd, 65536).decode(errors="replace")
        meta = json.loads(text) if text.strip() else {}
        if not isinstance(meta, dict) or meta.get("released"):
            print(f"NOT_HELD {lock}", file=sys.stderr)
            return 1
        # F03: a quarantined lock is not released while descendants live,
        # even for the recorded owner.
        if meta.get("quarantined"):
            pgid = int(meta.get("pgid", 0) or 0)
            if pgid and _count_group(pgid) > 0:
                print(f"REFUSED_RELEASE quarantined: descendants live in group {pgid}",
                      file=sys.stderr)
                return 1
        pid = meta.get("pid", -1)
        if pid == os.getpid():
            note = "RELEASED"
        elif stale_ok and not _pid_alive(pid):
            note = "RELEASED_STALE (holder pid dead)"
        else:
            print(f"NOT_OWNER (holder pid={pid})", file=sys.stderr)
            return 1
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps({"released": True, "pid": pid,
                                 "released_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}).encode())
        os.fsync(fd)
        print(note, file=sys.stderr if "STALE" in note else sys.stdout)
        if record:
            _evidence(lock_dir, "release", name, 0)
        return 0
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def release(name: str, lock_dir: Path, record: bool = False) -> int:
    return _release(name, lock_dir, record, stale_ok=True)


def status(name: str, lock_dir: Path) -> int:
    if not _NAME_OK.match(name):
        print("status: invalid name", file=sys.stderr)
        return 2
    lock = _lock_path(lock_dir, name)
    if not lock.exists():
        print(json.dumps({"held": False}))
        return 0
    meta = _read_content(lock)
    if not meta or meta.get("released"):
        print(json.dumps({"held": False}))
        return 0
    pid = meta.get("pid", -1)
    meta["held"] = True
    meta["pid_alive"] = _pid_alive(pid)
    meta["stale"] = _is_stale(meta)
    meta["age_hours"] = round(_lock_age(meta) / 3600.0, 2)
    print(json.dumps(meta))
    return 0


def run_scoped(name: str, lock_dir: Path, timeout: float, cmd_timeout: float | None,
               cmd: list, record: bool) -> int:
    """Acquire, run the protected command in an owned process group (owner stays
    alive), terminate the group on timeout/SIGTERM/SIGINT, verify no descendants
    remain, then release. Never releases while a protected descendant lives."""
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        print("run_scoped: command required after --", file=sys.stderr)
        return 2
    rc = acquire(name, lock_dir, timeout, record, None)
    if rc != 0:
        return rc

    state = {"proc": None, "pgid": 0}

    def _on_signal(signum, frame):
        proc, pgid = state["proc"], state["pgid"]
        if proc is not None and proc.poll() is None and pgid:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        raise SystemExit(143 if signum == signal.SIGTERM else 130)

    old_term = signal.signal(signal.SIGTERM, _on_signal)
    old_int = signal.signal(signal.SIGINT, _on_signal)
    try:
        proc = subprocess.Popen(cmd, start_new_session=True)
        state["proc"] = proc
        state["pgid"] = os.getpgid(proc.pid)
        print(f"process_group {state['pgid']}", flush=True)
        if cmd_timeout:
            try:
                proc.wait(timeout=cmd_timeout)
                rc = proc.returncode
            except subprocess.TimeoutExpired:
                _terminate_group(proc, state["pgid"])
                rc = 124
        else:
            proc.wait()
            rc = proc.returncode
    finally:
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)
        proc, pgid = state["proc"], state["pgid"]
        if proc is not None and proc.poll() is None and pgid:
            _terminate_group(proc, pgid)
        quarantined = False
        if pgid:
            # R03: never ignore the descendant count.  Ownership is safe to
            # check here: the group was created by start_new_session below.
            # SIGTERM-ignoring descendants get one bounded SIGKILL sweep; if
            # they still live, the lock is quarantined (NOT released).
            n = _count_group(pgid)
            if n:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                n = _count_group(pgid)
                if n:
                    quarantined = True
                    _mark_quarantined(name, lock_dir, pgid)
                    print(f"QUARANTINED {n} descendant(s) still in group {pgid}; "
                          f"lock held until they exit or are reclaimed out-of-band",
                          file=sys.stderr, flush=True)
        if not quarantined:
            release(name, lock_dir, record)
        else:
            rc = 144  # quarantined: lock held, caller must not assume success
    return rc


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
            if a == "--record":
                record = True
                i += 1
                continue
            if a == "--name" and i + 1 < len(argv):
                name = argv[i + 1]
            elif a == "--lock-dir" and i + 1 < len(argv):
                lock_dir = Path(argv[i + 1])
            elif a == "--timeout" and i + 1 < len(argv):
                timeout = float(argv[i + 1])
            elif a == "--cmd-timeout" and i + 1 < len(argv):
                cmd_timeout = float(argv[i + 1])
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