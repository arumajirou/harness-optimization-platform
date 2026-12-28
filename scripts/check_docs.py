"""Reproducible documentation checks: relative markdown links and YAML parsing.

The pure functions (:func:`scan_markdown_links` / :func:`parse_yaml_files`) walk
the filesystem under a given root and are git-independent, so they can be
tested with ``tmp_path``. The CLI layer enumerates git-tracked files via
``git ls-files`` and reuses the same per-file logic. Links inside inline code
spans and fenced code blocks are illustrative text rather than document
links, so they are excluded from the scan.
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

import yaml

_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]*)\)")
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_FENCE_PREFIXES = ("```", "~~~")


def _strip_code(text: str) -> str:
    """Remove fenced code blocks and inline code spans from markdown text."""
    kept: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith(_FENCE_PREFIXES):
            in_fence = not in_fence
            continue
        if not in_fence:
            kept.append(line)
    return re.sub(r"(`+)(.*?)\1", "", "\n".join(kept), flags=re.DOTALL)


def _has_unclosed_fence(text: str) -> bool:
    """Return True if the markdown text has an unclosed fence at EOF."""
    in_fence = False
    for line in text.splitlines():
        if line.lstrip().startswith(_FENCE_PREFIXES):
            in_fence = not in_fence
    return in_fence


def check_unclosed_fences(root: Path) -> list[str]:
    """Return ``"<display>: unclosed fence"`` for every markdown file under *root*
    that ends with a fence still open.  Used by the CLI to emit a warning;
    does not affect exit code or link/yaml counts."""
    warnings: list[str] = []
    for path in sorted(root.rglob("*.md")):
        if _has_unclosed_fence(path.read_text(encoding="utf-8")):
            warnings.append(f"{path}: unclosed fence")
    return warnings


def _is_external(target: str) -> bool:
    """True for anchors and URI schemes (http, mailto, ...) that are not local files."""
    if not target or target.startswith("#"):
        return True
    return bool(_SCHEME_RE.match(target))


def _local_link_targets(text: str) -> list[str]:
    """Return local link targets of markdown text with code spans/fences removed."""
    targets: list[str] = []
    for match in _LINK_RE.finditer(_strip_code(text)):
        target = match.group(1).strip()
        if _is_external(target):
            continue
        if not target.split("#", 1)[0]:
            continue
        targets.append(target)
    return targets


def _resolve_target(md_file: Path, target: str) -> Path:
    """Resolve a link target relative to the directory of the markdown file."""
    return (md_file.parent / target.split("#", 1)[0]).resolve()


def _check_markdown_files(entries: Iterable[tuple[str, Path]]) -> tuple[int, list[str]]:
    """Shared link-check logic for (display path, file path) pairs."""
    checked = 0
    missing: list[str] = []
    for display, path in entries:
        for target in _local_link_targets(path.read_text(encoding="utf-8")):
            checked += 1
            if not _resolve_target(path, target).exists():
                missing.append(f"{display}: {target}")
    return checked, missing


def scan_markdown_links(root: Path) -> tuple[int, list[str]]:
    """Check relative links in every ``*.md`` file under ``root``.

    Returns ``(checked, missing)``: ``checked`` counts the local links examined
    and ``missing`` lists ``"<file>: <target>"`` entries for unresolvable links.
    """
    return _check_markdown_files((str(path), path) for path in sorted(root.rglob("*.md")))


def _yaml_error(yaml_file: Path) -> str | None:
    """Return the first line of the parse error for ``yaml_file``, or ``None``."""
    try:
        yaml.safe_load(yaml_file.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        message = str(exc)
        return message.splitlines()[0] if message else "YAMLError"
    return None


def _parse_yaml_files_entries(entries: Iterable[tuple[str, Path]]) -> tuple[int, list[str]]:
    """Shared YAML logic for (display path, file path) pairs."""
    parsed = 0
    failures: list[str] = []
    for display, path in entries:
        error = _yaml_error(path)
        if error is None:
            parsed += 1
        else:
            failures.append(f"{display}: {error}")
    return parsed, failures


def parse_yaml_files(root: Path) -> tuple[int, list[str]]:
    """Parse every ``*.yaml``/``*.yml`` file under ``root`` with ``yaml.safe_load``.

    Returns ``(parsed, failures)``: ``failures`` lists ``"<file>: <error>"``
    entries for files that could not be parsed.
    """
    files = sorted([*root.rglob("*.yaml"), *root.rglob("*.yml")])
    return _parse_yaml_files_entries(((str(path), path) for path in files))


def _git_ls_files(repo_root: Path) -> list[str]:
    """Return NUL-separated git-tracked markdown/YAML paths, repo-relative."""
    proc = subprocess.run(
        ["git", "ls-files", "-z", "*.md", "*.yaml", "*.yml"],
        cwd=repo_root,
        capture_output=True,
        check=True,
    )
    return [entry for entry in proc.stdout.decode("utf-8").split("\0") if entry]


def main() -> int:
    """CLI entry point: summarize tracked docs; exit 1 on missing links or YAML failures."""
    repo_root = Path(__file__).resolve().parents[1]
    tracked = _git_ls_files(repo_root)
    md_entries = ((rel, repo_root / rel) for rel in tracked if rel.endswith(".md"))
    yaml_rels = [rel for rel in tracked if rel.endswith((".yaml", ".yml"))]

    checked, missing = _check_markdown_files(md_entries)
    parsed, failures = _parse_yaml_files_entries((rel, repo_root / rel) for rel in yaml_rels)

    print(f"links: {checked} checked / {len(missing)} missing")
    print(f"yaml: {parsed}/{len(yaml_rels)} parsed")
    for entry in missing:
        print(f"missing: {entry}")
    for entry in failures:
        print(f"yaml-failed: {entry}")
    # Unclosed fence warning (does not affect exit code or counts)
    fence_warnings = check_unclosed_fences(repo_root)
    for entry in fence_warnings:
        print(f"warning: {entry}")
    return 1 if missing or failures else 0


if __name__ == "__main__":
    sys.exit(main())
