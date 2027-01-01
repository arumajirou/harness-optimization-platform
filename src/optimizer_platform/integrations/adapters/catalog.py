"""The inventory of adapters: where each came from, what was found out about it, and what is on this computer."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .basalt import MODELS, check
from .files import AdapterFileError, bad_values, read, sha256

# usable: the published configuration fits Basalt; unsupported: Basalt cannot load it; skip: not for this purpose.
VERDICTS = ("usable", "unsupported", "skip")
_KEYS = {"id", "model", "repo", "revision", "file", "size", "sha256", "license", "purpose", "scale", "verdict", "reason", "alias"}


class CatalogError(ValueError):
    """The inventory file cannot be used."""


@dataclass(frozen=True)
class Entry:
    id: str
    model: str
    repo: str
    verdict: str
    reason: str
    purpose: str = ""
    file: str = ""
    size: int | None = None
    sha256: str = ""
    revision: str = ""
    license: str = ""
    scale: float = 1.0
    alias: str = ""


def load(path: Path) -> tuple[Entry, ...]:
    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        entries = tuple(_entry(item) for item in raw["adapters"])
    except (tomllib.TOMLDecodeError, KeyError, TypeError, AttributeError) as exc:
        raise CatalogError(f"{Path(path).name}: {type(exc).__name__}: {exc}") from exc
    for name in ("id", "alias"):
        values = [getattr(entry, name) for entry in entries if getattr(entry, name)]
        if len(set(values)) != len(values):
            raise CatalogError(f"the same {name} twice")
    return entries


def _entry(item: dict[str, Any]) -> Entry:
    unknown = set(item) - _KEYS
    if unknown:
        raise CatalogError(f"{item.get('id')}: unknown keys {sorted(unknown)}")
    entry = Entry(**item)
    if entry.model not in MODELS or entry.verdict not in VERDICTS or not entry.reason:
        raise CatalogError(f"{entry.id}: a known model, a verdict and its reason are required")
    if entry.sha256 and not re.fullmatch(r"[0-9a-f]{64}", entry.sha256):
        raise CatalogError(f"{entry.id}: a bad sha256")
    if entry.alias and entry.verdict != "usable":
        raise CatalogError(f"{entry.id}: only a usable adapter gets a model name")
    if Path(entry.file).is_absolute() or ".." in Path(entry.file).parts:
        raise CatalogError(f"{entry.id}: file must stay inside its repository")
    return entry


def downloads(entries: Iterable[Entry], present: Iterable[str] = ()) -> tuple[list[Entry], int]:
    """The usable adapters whose hash is not among `present`, and their total size."""

    have = set(present)
    wanted = [e for e in entries if e.verdict == "usable" and e.file and (not e.sha256 or e.sha256 not in have)]
    return wanted, sum(entry.size or 0 for entry in wanted)


def inspect(path: Path, model: str, mode: str | None = None, values: bool = True) -> dict[str, Any]:
    """The static check of one file: hash, structure, fit to the model, and NaN, infinite or all-zero tensors."""

    path = Path(path)
    result: dict[str, Any] = {"name": path.name if path.is_dir() or path.suffix == ".gguf" else path.parent.name, "model": model}
    try:
        adapter = read(path)
        report = check(adapter, MODELS[model], mode)
        problems, notes = list(report.problems), list(report.notes)
        if values:
            infinite, zero = bad_values(adapter)
            problems += [f"{name}: NaN or infinity" for name in infinite]
            if zero:
                notes.append(f"{len(zero)} tensors hold only zeros")
        result |= {
            "format": adapter.kind,
            "sha256": sha256(adapter.path),
            "bytes": adapter.path.stat().st_size,
            "modules": report.modules,
            "ranks": list(report.ranks),
            "layers": list(report.layers),
            "factor_scale": report.factor_scale,
            "values_checked": values,
        }
    except (AdapterFileError, OSError) as exc:
        problems, notes = [str(exc) if isinstance(exc, AdapterFileError) else type(exc).__name__], []
    return result | {"ok": not problems, "problems": problems, "notes": notes}


def duplicates(results: Iterable[dict[str, Any]]) -> list[list[str]]:
    """Names of files with the same content."""

    groups: dict[str, list[str]] = {}
    for result in results:
        if result.get("sha256"):
            groups.setdefault(result["sha256"], []).append(result["name"])
    return [names for names in groups.values() if len(names) > 1]
