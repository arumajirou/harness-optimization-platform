"""Evidence integrity: SHA256SUMS manifests for evidence directories.
verify_manifest reports tampered and missing files so audit trails cannot be
altered silently."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path


def _sha256_beneath(base: Path, relative: Path) -> str:
    """Hash a regular file without following any path-component symlink."""
    parts = relative.parts
    if relative.is_absolute() or not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe evidence path: {relative}")
    dir_fd = os.open(base, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        for part in parts[:-1]:
            next_fd = os.open(
                part,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=dir_fd,
            )
            os.close(dir_fd)
            dir_fd = next_fd
        fd = os.open(parts[-1], os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0), dir_fd=dir_fd)
        with os.fdopen(fd, "rb") as fh:
            h = hashlib.sha256()
            for chunk in iter(lambda: fh.read(65536), b""):
                h.update(chunk)
            return h.hexdigest()
    finally:
        os.close(dir_fd)


def write_manifest(paths: list[Path], manifest_path: Path) -> None:
    manifest_path = Path(manifest_path)
    base = manifest_path.parent.resolve()
    lines = []
    for p in sorted(paths):
        target = Path(p).resolve()
        if not target.is_relative_to(base):
            raise ValueError(f"evidence path escapes manifest directory: {p}")
        relative = target.relative_to(base)
        lines.append(f"{_sha256_beneath(base, relative)}  {relative}")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{manifest_path.name}.", dir=base)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            os.fchmod(tmp.fileno(), 0o600)
            tmp.write("\n".join(lines) + "\n")
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, manifest_path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def verify_manifest(manifest_path: Path) -> list[str]:
    """Returns a list of problem strings ([] when the manifest is intact).

    Entries whose relative path escapes the manifest directory (``..``,
    absolute paths, symlink tricks) are reported as ``escape:`` and never
    followed — a tampered manifest cannot read outside the evidence tree."""
    manifest_path = Path(manifest_path)
    base = manifest_path.parent.resolve()
    problems: list[str] = []
    try:
        fd = os.open(manifest_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "r", encoding="utf-8") as manifest:
            entries = manifest.read().splitlines()
    except OSError as exc:
        return [f"unreadable: {exc}"]
    if not any(line.strip() for line in entries):
        return ["empty: manifest has no entries"]
    for raw in entries:
        raw = raw.strip()
        if not raw:
            continue
        digest, _, rel = raw.partition("  ")
        if rel and (rel.startswith("/") or ".." in Path(rel).parts):
            problems.append(f"escape: {rel!r}")
            continue
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest) or not rel:
            problems.append(f"malformed: {raw!r}")
            continue
        relative = Path(rel)
        target = (base / relative).resolve()
        if not target.is_relative_to(base):
            problems.append(f"escape: {rel!r}")
            continue
        try:
            actual = _sha256_beneath(base, relative)
        except FileNotFoundError:
            problems.append(f"missing: {rel}")
            continue
        except OSError:
            problems.append(f"escape: {rel!r}")
            continue
        if actual != digest:
            problems.append(f"tampered: {rel}")
    return problems
