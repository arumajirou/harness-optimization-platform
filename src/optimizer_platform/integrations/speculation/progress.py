"""Show a running comparison in a terminal: a bar, the time left, and the table so far."""

from __future__ import annotations

import json
import time
import unicodedata
from pathlib import Path
from typing import Any

from .report import compare, totals
from .run import PLAN, read_records

_BAR = 40


def _pad(text: str, width: int) -> str:
    """Japanese letters take two columns."""

    used = sum(2 if unicodedata.east_asian_width(letter) in "WFA" else 1 for letter in text)
    return text + " " * max(0, width - used)


def _clock(seconds: float) -> str:
    return time.strftime("%H:%M", time.localtime(seconds))


def render(folder: Path, now: float | None = None) -> str:
    plan: dict[str, Any] = json.loads((folder / PLAN).read_text(encoding="utf-8"))
    now = time.time() if now is None else now
    wanted = {variant["id"] for variant in plan["variants"]}
    records = [record for record in read_records(folder / "trials.raw.jsonl") if record["variant"] in wanted]
    total, done = plan["total"], min(len(records), plan["total"])
    share = done / total if total else 1.0
    bar = "█" * int(_BAR * share) + "░" * (_BAR - int(_BAR * share))
    lines = [f"[{bar}] {share:4.0%}  {done}/{total}件"]
    fresh = done - plan["done_before"]
    if done >= total:
        lines.append("測定は終わりました。")
    elif fresh > 0:
        left = (now - plan["started"]) / fresh * (total - done)
        lines.append(f"残り約{left / 60:.0f}分（{_clock(now + left)}ごろ）")
    if plan["deadline"] and done < total:
        lines.append(f"時間の上限: {_clock(plan['deadline'])}")
    baseline = plan["variants"][0]["id"]
    lines += ["", _pad("方式", 36) + "件数  正解  tok/s  生成の速さ（今=1.00）"]
    for variant in plan["variants"]:
        own = [record for record in records if record["variant"] == variant["id"]]
        if not own:
            lines.append(_pad(variant["title"], 36) + "   0  （まだ）")
            continue
        sums = totals(own)
        speed = compare(records, variant["id"], baseline)
        ratio = "基準" if variant["id"] == baseline else "—" if speed is None else f"{speed['ratio']:.2f}倍"
        errors = f"  エラー{sums['errors']:.0f}件" if sums["errors"] else ""
        lines.append(
            _pad(variant["title"], 36)
            + f"{len(own):4d}  {sums['score']:4.0%}  {sums['tokens_per_second']:5.0f}  {ratio}{errors}"
        )
    lines += ["", "途中の数字です。件数がそろうまで、順位は決められません。"]
    return "\n".join(lines)


def watch(folder: Path, every: float) -> None:
    while True:
        print("\033[2J\033[H" + render(folder), flush=True)
        time.sleep(every)
