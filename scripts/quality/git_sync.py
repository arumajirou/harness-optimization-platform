#!/usr/bin/env python3
"""Git synchronization / divergence detection (V3 Task 6). Read-only:
never fetches implicitly (unless --fetch), never mutates refs, worktrees or
the index. Reports ahead/behind, staged/unstaged/untracked classification,
duplicate patch-id detection over local-only commits, and an audit JSON.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path


def classify_status(porcelain: str) -> dict:
    out = {"staged": [], "unstaged": [], "untracked": []}
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        if line.startswith("? "):
            out["untracked"].append(line[2:].strip())
            continue
        tokens = line.split(" ")
        # porcelain v2: optional leading version digit, then XY status field
        xy = tokens[1] if tokens[0].isdigit() and len(tokens) > 1 else tokens[0]
        path = line.rsplit(" ", 1)[-1].strip()
        if xy and xy[0] not in ".":
            out["staged"].append(path)
        if len(xy) > 1 and xy[1] not in ". ":
            out["unstaged"].append(path)
    return out


def parse_ahead_behind(text: str) -> dict:
    parts = text.replace("\t", " ").split()
    ahead, behind = int(parts[0]), int(parts[1])
    return {"ahead": ahead, "behind": behind}


def find_duplicate_patches(bodies: list[str]) -> list[list[int]]:
    seen: dict[str, list[int]] = {}
    for i, b in enumerate(bodies):
        seen.setdefault(hashlib.sha256(b.encode()).hexdigest(), []).append(i)
    return [v for v in seen.values() if len(v) >= 2]


def _git(args: list[str], repo: Path, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True,
                          text=True, check=False, timeout=timeout)


def report(repo: Path, do_fetch: bool) -> dict:
    if do_fetch:
        _git(["fetch", "--quiet"], repo, timeout=60)
    head = _git(["rev-parse", "HEAD"], repo).stdout.strip()
    branch = _git(["branch", "--show-current"], repo).stdout.strip()
    upstream = _git(["rev-parse", "--abbrev-ref", "@{upstream}"], repo)
    if upstream.returncode == 0:
        div = parse_ahead_behind(_git(["rev-list", "--left-right", "--count",
                                       "HEAD...@{upstream}"], repo).stdout.strip() or "0\t0")
    else:
        div = {"ahead": None, "behind": None, "note": "no upstream"}
    status = classify_status(_git(["status", "--porcelain=v2"], repo).stdout)
    result = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo": str(repo),
        "head": head,
        "branch": branch,
        "divergence": div,
        "status": status,
        "counts": {k: len(v) for k, v in status.items()},
    }
    # duplicate patch-ids among local-only commits (best-effort; skipped without upstream)
    if div.get("ahead"):
        log = _git(["log", "--pretty=format:%H", "@{upstream}..HEAD"], repo)
        shas = log.stdout.split()
        bodies = [_git(["show", "--pretty=format:", s], repo).stdout for s in shas]
        result["duplicate_patch_groups"] = find_duplicate_patches(bodies)
    return result


def selftest() -> dict:
    assert classify_status("? a.py\n")["untracked"] == ["a.py"]
    assert parse_ahead_behind("2\t5") == {"ahead": 2, "behind": 5}
    assert find_duplicate_patches(["x", "x", "y"]) == [[0, 1]]
    return {"selftest": "ok"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--fetch", action="store_true", help="explicitly allow network fetch")
    args = ap.parse_args()
    if args.selftest:
        print(json.dumps(selftest()))
        return 0
    data = report(args.repo, do_fetch=args.fetch)
    print(json.dumps(data, indent=1) if args.json else json.dumps(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
