"""Campaign files: atomic state, immutable attempts, hashes taken after the last writer.

Standard library only (frozen into every campaign for the watchdog).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any

from optimizer_platform.integrations.benchmarks.host_probe import all_pids, sha256_file

SUMS = "SHA256SUMS"

# Terminal campaign states. Work outcome and service outcome are both visible;
# a later state never hides a failed restoration.
COMPLETED = "COMPLETED"
COMPLETED_RESTORE_FAILED = "COMPLETED_RESTORE_FAILED"
ABORTED_SERVICE_UNTOUCHED = "ABORTED_SERVICE_UNTOUCHED"
ABORTED_RESTORED = "ABORTED_RESTORED"
ABORTED_RESTORE_FAILED = "ABORTED_RESTORE_FAILED"
_CONFIG_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:+-]{0,199}")


class EvidenceError(RuntimeError):
    pass


class WritersActive(EvidenceError):
    pass


class TerminalStateError(EvidenceError):
    pass


# ------------------------------------------------------------------ atomic files


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write_tmp(path: Path, text: str) -> Path:
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    return tmp


def atomic_write_text(path: str | Path, text: str) -> None:
    """Replace the whole file durably; readers see the old or the new version."""
    path = Path(path)
    os.replace(_write_tmp(path, text), path)
    _fsync_dir(path.parent)


def atomic_write_json(path: str | Path, obj: Any) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=1) + "\n")


def read_json(path: str | Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def terminal_phase(*, completed: bool, restore_needed: bool, restored: bool) -> str:
    if restore_needed and not restored:
        return COMPLETED_RESTORE_FAILED if completed else ABORTED_RESTORE_FAILED
    if completed:
        return COMPLETED
    return ABORTED_RESTORED if restore_needed else ABORTED_SERVICE_UNTOUCHED


def write_progress(
    path: str | Path, *, phase: str, terminal: bool = False, **fields: Any
) -> dict:
    """Publish PROGRESS.json. A terminal state may be corrected, never reopened."""
    previous = read_json(path, {}) or {}
    if previous.get("terminal") and not terminal:
        raise TerminalStateError(
            f"{previous.get('phase')} is terminal; refusing {phase}"
        )
    doc = {
        "schema": 1,
        "phase": phase,
        "terminal": terminal,
        "revision": int(previous.get("revision", 0)) + 1,
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        **fields,
    }
    atomic_write_json(path, doc)
    return doc


# ------------------------------------------------------------------ attempts


def record_digest(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    return hashlib.sha256(
        json.dumps(body, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()


class AttemptStore:
    """One read-only file per attempt; a retry adds a file and never replaces one."""

    def __init__(self, campaign_dir: str | Path):
        self.root = Path(campaign_dir) / "attempts"

    def write(self, record: dict) -> dict:
        config_id = str(record.get("config_id"))
        if not _CONFIG_ID.fullmatch(config_id):
            raise ValueError(f"unsafe config_id {config_id!r}")
        folder = self.root / config_id
        folder.mkdir(parents=True, exist_ok=True)
        number = max((int(p.stem) for p in folder.glob("[0-9]*.json")), default=0)
        while True:
            number += 1
            saved = {**record, "attempt": number}
            saved["record_sha256"] = record_digest(saved)
            target = folder / f"{number:04d}.json"
            tmp = _write_tmp(
                target, json.dumps(saved, ensure_ascii=False, indent=1) + "\n"
            )
            os.chmod(tmp, 0o444)
            try:
                os.link(tmp, target)  # fails if the attempt exists; never overwrites
            except FileExistsError:
                continue
            finally:
                tmp.unlink()
            _fsync_dir(folder)
            return saved

    def read_all(self) -> list[dict]:
        out = []
        for path in sorted(self.root.glob("*/[0-9]*.json")):
            record = read_json(path)
            if not isinstance(record, dict) or record.get(
                "record_sha256"
            ) != record_digest(record):
                raise EvidenceError(f"attempt record altered or unreadable: {path}")
            out.append(record)
        return out


# ------------------------------------------------------------------ finalization


def open_writers(directory: str | Path) -> list[tuple[int, str]]:
    """(pid, path) for every process with a file under ``directory`` open for writing."""
    base = os.path.realpath(directory) + os.sep
    out = []
    for pid in sorted(all_pids()):
        try:
            fds = os.listdir(f"/proc/{pid}/fd")
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(f"/proc/{pid}/fd/{fd}")
                if not target.startswith(base):
                    continue
                info = Path(f"/proc/{pid}/fdinfo/{fd}").read_text()
            except OSError:
                continue
            m = re.search(r"^flags:\s*([0-7]+)", info, re.M)
            if m is None or int(m.group(1), 8) & os.O_ACCMODE != os.O_RDONLY:
                out.append((pid, target))
    return out


def _evidence_files(directory: Path) -> list[Path]:
    return sorted(
        p
        for p in directory.rglob("*")
        if p.is_file() and not p.is_symlink() and p != directory / SUMS
    )


def finalize_evidence(
    directory: str | Path, *, timeout_seconds: float = 60.0, sleep=time.sleep
) -> Path:
    """Hash every file once, only after no process can still write into the directory."""
    directory = Path(directory)
    if (directory / SUMS).exists():
        raise EvidenceError(f"{directory / SUMS} already exists; evidence is final")
    end = time.monotonic() + timeout_seconds
    while writers := open_writers(directory):
        if time.monotonic() >= end:
            raise WritersActive(f"still open for writing: {writers}")
        sleep(1.0)
    lines = [
        f"{sha256_file(p)}  {p.relative_to(directory)}"
        for p in _evidence_files(directory)
    ]
    atomic_write_text(directory / SUMS, "\n".join(lines) + "\n")
    os.chmod(directory / SUMS, 0o444)
    return directory / SUMS


def verify_evidence_dir(directory: str | Path) -> list[str]:
    """Differences between the directory and its SHA256SUMS; empty means intact."""
    directory = Path(directory)
    recorded = {}
    for line in (directory / SUMS).read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        recorded[name] = digest
    present = {str(p.relative_to(directory)): p for p in _evidence_files(directory)}
    bad = [f"{n}: missing" for n in recorded.keys() - present.keys()]
    bad += [f"{n}: not recorded" for n in present.keys() - recorded.keys()]
    bad += [
        f"{n}: hash mismatch"
        for n in recorded.keys() & present.keys()
        if sha256_file(present[n]) != recorded[n]
    ]
    return sorted(bad)
