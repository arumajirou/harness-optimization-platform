"""Generate SHA256SUMS + evidence summary for a quality run directory."""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--evidence-dir", required=True)
    args = ap.parse_args()
    ev = Path(args.evidence_dir)
    if not ev.is_dir():
        print(f"evidence dir not found: {ev}", flush=True)
        return 1
    results = {}
    for p in sorted(ev.glob("*.result.json")):
        results[p.stem.replace(".result", "")] = json.loads(p.read_text())
    summary_path = ev / "check-summary.json"
    if summary_path.is_file():
        results["_check_summary"] = json.loads(summary_path.read_text())
    (ev / "evidence-summary.json").write_text(json.dumps({
        "generated_utc": datetime.datetime.now(datetime.UTC).isoformat(),
        "evidence_dir": str(ev),
        "steps": results}, indent=1) + "\n")
    sums = []
    for f in sorted(ev.rglob("*")):
        if f.is_file() and f.name != "SHA256SUMS":
            sums.append(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.relative_to(ev)}")
    (ev / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    print(f"evidence: {len(sums)} files hashed in {ev}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
