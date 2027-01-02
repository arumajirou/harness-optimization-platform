#!/usr/bin/env python3
"""Parse UDEO v2 campaign_raw.txt (ARM|run|summary|WALL=... lines) into a
TEST_PERFORMANCE_MATRIX.csv with per-arm median/min/max and delta vs the
serial arm. Stdlib only. Usage: parse_v2_campaign.py <raw.txt> <out.csv>

Adopted statistics use EXIT=0 runs only (superseded failed runs remain in
the raw log; all_exit0 records whether every logged run passed)."""
from __future__ import annotations

import csv
import re
import statistics
import sys
from pathlib import Path

LINE = re.compile(
    r"^([a-z0-9_-]+)\|run(\d+)\|(.*)\|WALL=([\d.]+) USER=([\d.]+) SYS=([\d.]+) "
    r"MAXRSS_KB=(\d+) EXIT=(\d+)")


def main() -> int:
    raw, out = Path(sys.argv[1]), Path(sys.argv[2])
    arms: dict[str, list] = {}
    for line in raw.read_text(errors="replace").splitlines():
        m = LINE.match(line.strip())
        if m:
            arms.setdefault(m.group(1), []).append(
                {"summary": m.group(3), "wall": float(m.group(4)),
                 "user": float(m.group(5)), "sys": float(m.group(6)),
                 "rss": int(m.group(7)), "exit": int(m.group(8))})
    if not arms:
        print("no arm lines found", file=sys.stderr)
        return 1
    serial_rows = [r for r in arms.get("serial", []) if r["exit"] == 0]
    serial = statistics.median(r["wall"] for r in serial_rows) if serial_rows else 0
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["arm", "runs", "median_wall_s", "min_wall_s", "max_wall_s",
                    "median_user_s", "median_maxrss_kb", "all_exit0",
                    "delta_vs_serial_pct", "summary_example"])
        for arm, rows in arms.items():
            ok = [r for r in rows if r["exit"] == 0]
            if not ok:
                continue
            walls = [r["wall"] for r in ok]
            med = statistics.median(walls)
            delta = round((med - serial) / serial * 100, 1) if serial else ""
            w.writerow([arm, len(ok), round(med, 2), round(min(walls), 2),
                        round(max(walls), 2),
                        round(statistics.median(r["user"] for r in ok), 2),
                        statistics.median(r["rss"] for r in ok),
                        all(r["exit"] == 0 for r in rows), delta,
                        ok[0]["summary"][:80]])
    print(f"matrix written: {out} ({len(arms)} arms)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())