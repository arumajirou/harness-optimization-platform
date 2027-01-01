#!/usr/bin/env python3
"""Baseline fingerprint ledger for ruff / mypy / gitleaks (V2 Task 1).

Fingerprint = tool|file_path|rule_id|normalized_message (line numbers excluded:
they shift with edits). introduced_sha via git blame; first_seen = build date;
status = baseline|new. Gitleaks findings are never auto-accepted: compare()
always emits review_required for them.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

RUFF_LINE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+):(?P<col>\d+): (?P<rule>[A-Z]+\d+) (?P<msg>.+)$")
MYPY_LINE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+): error: (?P<msg>.+?) \[(?P<rule>[^\]]+)\]$")


def normalize(_tool: str, file_path: str, rule_id: str, message: str, line: int | None = None) -> str:
    msg = re.sub(r"\bat line \d+\b", "", message)
    msg = re.sub(r"\s+", "-", msg.strip().lower())
    msg = re.sub(r"[^a-z0-9\-|]", "", msg)
    # gitleaks: distinct findings in one file must not collapse (Phase 3.3 RC12/R13)
    suffix = f"|{line}" if line is not None and _tool == "gitleaks" else ""
    return f"{_tool}|{file_path}|{rule_id}|{msg}{suffix}"


def parse_ruff(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        m = RUFF_LINE.match(line.strip())
        if m:
            out.append({"file_path": m["file"], "line": int(m["line"]),
                        "rule_id": m["rule"], "message": m["msg"]})
    return out


def parse_mypy(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        m = MYPY_LINE.match(line.strip())
        if m:
            out.append({"file_path": m["file"], "line": int(m["line"]),
                        "rule_id": m["rule"], "message": m["msg"]})
    return out


def parse_gitleaks(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    out = []
    for f in data:
        out.append({"file_path": f.get("File", ""), "rule_id": f.get("RuleID", ""),
                    "message": f.get("Description", ""), "line": f.get("StartLine", 0)})
    return out


def _blame_sha(file_path: str, line: int) -> str:
    r = subprocess.run(["git", "blame", "-L", f"{line},{line}", "--porcelain", "--", file_path],
                       cwd=str(REPO), capture_output=True, text=True, check=False)
    if r.returncode != 0:
        return ""
    sha = r.stdout.split(" ", 1)[0]
    return "uncommitted" if sha.startswith("0000000") else sha[:12]


def _decorate(tool: str, items: list[dict]) -> list[dict]:
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for it in items:
        out.append({
            "tool": tool,
            "file_path": it["file_path"],
            "rule_id": it["rule_id"],
            "normalized_fingerprint": normalize(tool, it["file_path"], it["rule_id"],
                                                it["message"], it.get("line")),
            "introduced_sha": _blame_sha(it["file_path"], it["line"]) if it.get("line") else "",
            "first_seen": now,
            "status": "baseline",
        })
    return out


def _default_runners() -> dict:
    ruff = subprocess.run(["uv", "run", "--extra", "dev", "ruff", "check", ".",
                           "--output-format", "concise"],
                          cwd=str(REPO), capture_output=True, text=True, check=False)
    mypy = subprocess.run(["uv", "run", "--extra", "dev", "mypy", "src"],
                          cwd=str(REPO), capture_output=True, text=True, check=False)
    return {"ruff": (ruff.returncode, ruff.stdout), "mypy": (mypy.returncode, mypy.stdout)}


def build(mode: str = "baseline", prev: dict | None = None, runners: dict | None = None,
          gitleaks_path: Path | None = None, gitleaks_text: str | None = None) -> dict:
    """Phase 3.3 RC3: a failed scanner run never erases reviewed baseline entries;
    gitleaks findings come from an explicit report (no hard-coded historical path)."""
    runners = runners if runners is not None else _default_runners()
    prev = prev or {}
    ledger = {"generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": mode}
    for tool in ("ruff", "mypy"):
        rc, text = runners.get(tool, (1, ""))
        items = parse_ruff(text) if tool == "ruff" else parse_mypy(text)
        failed = rc not in (0, 1) or (rc == 1 and not items and text.strip())
        if failed and prev.get(tool):
            ledger[tool] = prev[tool]  # preserve reviewed debt on scanner failure
        else:
            ledger[tool] = _decorate(tool, items)
    if gitleaks_text is None:
        gitleaks_text = gitleaks_path.read_text() if gitleaks_path and gitleaks_path.is_file() else "[]"
    ledger["gitleaks"] = _decorate("gitleaks", parse_gitleaks(gitleaks_text))
    return ledger


def _keyset(ledger: dict, tool: str) -> set:
    return {e.get("normalized_fingerprint") or e.get("fingerprint", "") for e in ledger.get(tool, [])}


def compare(baseline: dict, current: dict) -> dict:
    result = {"new": [], "resolved": [], "existing": [], "review_required": []}
    for tool in ("ruff", "mypy", "gitleaks"):
        b, c = _keyset(baseline, tool), _keyset(current, tool)
        result["existing"] += sorted(b & c)
        result["resolved"] += sorted(b - c)
        result["new"] += sorted(c - b)
        if tool == "gitleaks":
            result["review_required"] += sorted(b | c)
    return result


def selftest() -> int:
    b = {"ruff": [{"normalized_fingerprint": normalize("ruff", "a.py", "R1", "m1")}], "mypy": [], "gitleaks": []}
    c = {"ruff": [{"normalized_fingerprint": normalize("ruff", "a.py", "R1", "m1 changed")}], "mypy": [], "gitleaks": []}
    d = compare(b, c)
    assert len(d["new"]) == 1 and len(d["resolved"]) == 1
    print("fingerprint selftest OK")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--build", action="store_true", help="build ledger and write baseline_fingerprints.json")
    ap.add_argument("--compare", type=Path, help="compare current findings against a baseline ledger file")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    if args.build:
        out = REPO / "scripts" / "quality" / "baseline_fingerprints.json"
        prev = json.loads(out.read_text()) if out.is_file() else None
        reports = sorted((REPO / "var" / "quality").glob("*/gitleaks.json"))
        ledger = build("baseline", prev=prev,
                       gitleaks_path=reports[-1] if reports else None)
        out.write_text(json.dumps(ledger, indent=1, sort_keys=True) + "\n")
        print(json.dumps({t: len(ledger[t]) for t in ("ruff", "mypy", "gitleaks")}))
        return 0
    if args.compare:
        baseline = json.loads(args.compare.read_text())
        print(json.dumps(compare(baseline, build()), indent=1))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
