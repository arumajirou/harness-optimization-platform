#!/usr/bin/env python3
"""Git synchronization / divergence detection (V3 Task 6, Phase 3.3 RC13). Read-only:
never fetches implicitly (unless --fetch), never mutates refs, worktrees or
the index. Reports ahead/behind, staged/unstaged/untracked classification,
duplicate patch-id detection over local-only commits, and an audit JSON.
Failed fetch / failed rev-list are reported honestly, never as success/zero.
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
    """Parse `git status --porcelain=v2 -z` (NUL-separated) or legacy v1 lines.
    Handles paths with spaces and rename records (orig/new as separate fields)."""
    out = {"staged": [], "unstaged": [], "untracked": []}
    if "\x00" in porcelain:
        tokens = [t for t in porcelain.split("\x00") if t.strip() != ""]
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if tok == "? ":
                if i + 1 < len(tokens):
                    out["untracked"].append(tokens[i + 1])
                i += 2
                continue
            if tok and tok[0].isdigit():
                parts = tok.split(" ", 6)
                xy = parts[1] if len(parts) > 1 else ""
                if len(parts) > 6:
                    path = parts[6]
                elif tok[0] == "2" and i + 2 < len(tokens):
                    path = tokens[i + 2]  # rename: orig at i+1, new at i+2
                    i += 1
                else:
                    path = ""
                if xy and xy[0] not in ".":
                    out["staged"].append(path)
                if len(xy) > 1 and xy[1] not in ". ":
                    out["unstaged"].append(path)
            i += 1
        return out
    for line in porcelain.splitlines():
        if not line.strip():
            continue
        if line.startswith("? "):
            out["untracked"].append(line[2:].strip())
            continue
        tokens = line.split(" ")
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


def _patch_id(body: str) -> str:
    r = subprocess.run(["git", "patch-id", "--stable"], input=body,
                       capture_output=True, text=True, check=False, timeout=30)
    return r.stdout.split()[0] if r.stdout.split() else ""


def report(repo: Path, do_fetch: bool, runner=_git) -> dict:
    fetch_error = ""
    if do_fetch:
        fr = runner(["fetch", "--quiet"], repo, timeout=60)
        if fr.returncode != 0:
            fetch_error = (fr.stderr or "fetch failed").strip()
    head = runner(["rev-parse", "HEAD"], repo).stdout.strip()
    branch = runner(["branch", "--show-current"], repo).stdout.strip()
    upstream = runner(["rev-parse", "--abbrev-ref", "@{upstream}"], repo)
    if upstream.returncode == 0:
        rl = runner(["rev-list", "--left-right", "--count", "HEAD...@{upstream}"], repo)
        if rl.returncode != 0:
            div = {"ahead": None, "behind": None, "note": "rev_list_failed"}
        else:
            div = parse_ahead_behind(rl.stdout.strip() or "0\t0")
    else:
        div = {"ahead": None, "behind": None, "note": "no upstream"}
    status = classify_status(runner(["status", "--porcelain=v2"], repo).stdout)
    result = {
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo": str(repo),
        "head": head,
        "branch": branch,
        "divergence": div,
        "status": status,
        "counts": {k: len(v) for k, v in status.items()},
    }
    if fetch_error:
        result["fetch_error"] = fetch_error
    # duplicate patch-ids among local-only commits (context/whitespace-insensitive)
    if div.get("ahead"):
        log = runner(["log", "--pretty=format:%H", "@{upstream}..HEAD"], repo)
        shas = log.stdout.split()
        ids = [_patch_id(runner(["show", "--pretty=format:", s], repo).stdout) for s in shas]
        seen: dict[str, list[int]] = {}
        for i, pid in enumerate(ids):
            if pid:
                seen.setdefault(pid, []).append(i)
        result["duplicate_patch_groups"] = [v for v in seen.values() if len(v) >= 2]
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
    return 1 if data.get("fetch_error") else 0


if __name__ == "__main__":
    sys.exit(main())