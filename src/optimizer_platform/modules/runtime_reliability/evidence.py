"""Evidence integrity: SHA256SUMS manifests for evidence directories.
verify_manifest reports tampered and missing files so audit trails cannot be
altered silently."""
from __future__ import annotations

import hashlib
from pathlib import Path


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def write_manifest(paths: list[Path], manifest_path: Path) -> None:
    base = Path(manifest_path).parent
    lines = []
    for p in sorted(paths):
        lines.append(f"{_sha256_file(Path(p))}  {Path(p).relative_to(base)}")
    tmp = Path(manifest_path).with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    tmp.replace(manifest_path)


def verify_manifest(manifest_path: Path) -> list[str]:
    """Returns a list of problem strings ([] when the manifest is intact).

    Entries whose relative path escapes the manifest directory (``..``,
    absolute paths, symlink tricks) are reported as ``escape:`` and never
    followed — a tampered manifest cannot read outside the evidence tree."""
    manifest_path = Path(manifest_path)
    base = manifest_path.parent.resolve()
    problems: list[str] = []
    for raw in manifest_path.read_text().splitlines():
        raw = raw.strip()
        if not raw:
            continue
        digest, _, rel = raw.partition("  ")
        if not rel or rel.startswith("/") or ".." in Path(rel).parts:
            problems.append(f"escape: {rel!r}")
            continue
        target = (base / rel).resolve()
        if not target.is_relative_to(base):
            problems.append(f"escape: {rel!r}")
            continue
        if not target.exists():
            problems.append(f"missing: {rel}")
        elif _sha256_file(target) != digest:
            problems.append(f"tampered: {rel}")
    return problems
