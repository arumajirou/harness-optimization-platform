"""Turn the local log into a summary and into the files that may be published."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from optimizer_platform.modules.evaluation.study import save_study

from .config import Study
from .workload import GROUPS

_BOOTSTRAP = 2000


def _speed(record: dict[str, Any]) -> float | None:
    """Milliseconds per generated token, from the engine's own clock."""

    timings = record.get("timings") or {}
    count, spent = timings.get("predicted_n"), timings.get("predicted_ms")
    return spent / count if count and spent else None


def compare(records: Iterable[dict[str, Any]], variant: str, baseline: str, seed: int = 0) -> dict[str, Any] | None:
    """Times faster than the baseline on the same prompts, with a 95% range.

    Problems, not single replies, are resampled: repeats of one problem resemble
    each other and would make the range look narrower than it is.
    """

    cells: dict[tuple[str, int], dict[str, float]] = defaultdict(dict)
    for record in records:
        speed = _speed(record)
        if "error" not in record and speed is not None:
            cells[(record["problem"], record["repeat"])][record["variant"]] = speed
    pairs: dict[str, list[float]] = defaultdict(list)
    for (problem, _), found in cells.items():
        if variant in found and baseline in found:
            pairs[problem].append(math.log(found[baseline] / found[variant]))
    if not pairs:
        return None
    means = [sum(values) / len(values) for values in pairs.values()]
    result: dict[str, Any] = {
        "ratio": math.exp(sum(means) / len(means)),
        "pairs": sum(len(values) for values in pairs.values()),
        "problems": len(means),
        "low": None,
        "high": None,
    }
    if len(means) >= 5:  # fewer problems cannot carry a range
        rng = random.Random(seed)
        draws = sorted(sum(rng.choices(means, k=len(means))) / len(means) for _ in range(_BOOTSTRAP))
        result["low"] = math.exp(draws[int(0.025 * _BOOTSTRAP)])
        result["high"] = math.exp(draws[int(0.975 * _BOOTSTRAP) - 1])
    return result


def verdict(speed: dict[str, Any] | None, score: float, baseline_score: float) -> str:
    if speed is None or speed["low"] is None:
        return "データ不足"
    if speed["low"] > 1:
        return "速い" if score >= baseline_score else "速いが正解が減った"
    return "遅い" if speed["high"] < 1 else "差は不明"


def _totals(records: Sequence[dict[str, Any]]) -> dict[str, float]:
    def add(key: str) -> float:
        return sum((record.get("timings") or {}).get(key) or 0 for record in records)

    score = sum(record["score"] for record in records)
    seconds = sum(record["seconds"] for record in records)
    drafted, spent = add("draft_n"), add("predicted_ms")
    return {
        "count": len(records),
        "errors": sum("error" in record for record in records),
        "score": score / len(records),
        "seconds_per_correct": seconds / score if score else math.inf,
        "tokens_per_second": 1000 * add("predicted_n") / spent if spent else 0.0,
        "acceptance": add("draft_n_accepted") / drafted if drafted else math.nan,
    }


def _seconds(totals: dict[str, float]) -> str:
    value = totals["seconds_per_correct"]
    return "—" if math.isinf(value) else f"{value:.2f}"


def _ratio(speed: dict[str, Any] | None) -> str:
    if speed is None:
        return "—"
    text = f"{speed['ratio']:.2f}倍"
    return text if speed["low"] is None else f"{text}（{speed['low']:.2f}〜{speed['high']:.2f}）"


def markdown(study: Study, records: Sequence[dict[str, Any]]) -> str:
    base = study.baseline.id
    # Totals are only comparable over the problems that the baseline finished too.
    by_variant: dict[str, dict[tuple[str, int], dict[str, Any]]] = defaultdict(dict)
    for record in records:
        by_variant[record["variant"]][(record["problem"], record["repeat"])] = record
    lines = [
        f"# {study.title}",
        "",
        study.question,
        "",
        f"「速さ」は、同じ問題で1トークンの生成にかかった時間を `{base}` と比べた倍率です。かっこは95%の範囲です。",
        "合計は、両方の方式で記録がある問題だけを使います。",
        "",
        "| 方式 | 判定 | 速さ | 正解率（基準） | 正解1つあたりの秒（基準） | tok/s | 先読みの採用率 | 件数 | エラー |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for variant in study.variants:
        shared = by_variant[variant.id].keys() & by_variant[base].keys()
        if not shared:
            continue
        own = _totals([by_variant[variant.id][key] for key in sorted(shared)])
        other = _totals([by_variant[base][key] for key in sorted(shared)])
        speed = compare(records, variant.id, base)
        result = "基準" if variant.id == base else verdict(speed, own["score"], other["score"])
        accepted = "—" if math.isnan(own["acceptance"]) else f"{own['acceptance']:.1%}"
        lines.append(
            f"| {variant.id} {variant.title} | {result} | {_ratio(speed)} | {own['score']:.1%}（{other['score']:.1%}） "
            f"| {_seconds(own)}（{_seconds(other)}） | {own['tokens_per_second']:.0f} "
            f"| {accepted} | {own['count']} | {own['errors']} |"
        )

    used = [group for group in GROUPS if any(record["group"] == group for record in records)]
    others = [variant for variant in study.variants[1:] if by_variant[variant.id]]
    if others:
        lines += ["", "## 問題の種類ごとの速さ", ""]
        lines.append("| 種類 | " + " | ".join(variant.id for variant in others) + " |")
        lines.append("|---|" + "---|" * len(others))
        for group in used:
            part = [record for record in records if record["group"] == group]
            cells = [_ratio(compare(part, variant.id, base)) for variant in others]
            lines.append(f"| {GROUPS[group][0]} | " + " | ".join(cells) + " |")

    lines += ["", "## 最初の文字までの準備（プロンプトを読む時間の平均、ミリ秒）", ""]
    lines += ["| 方式 | 長い文脈 | 元の会話に戻る |", "|---|---|---|"]
    for variant in study.variants:
        cells = []
        for group in ("long", "switch"):
            values = [
                record["timings"]["prompt_ms"]
                for record in by_variant[variant.id].values()
                if record["group"] == group and "prompt_ms" in (record.get("timings") or {})
            ]
            cells.append(f"{sum(values) / len(values):.0f}" if values else "—")
        if by_variant[variant.id]:
            lines.append(f"| {variant.id} | {cells[0]} | {cells[1]} |")
    if study.limits:
        lines += ["", "## 言えないこと", "", *(f"- {limit}" for limit in study.limits)]
    return "\n".join(lines) + "\n"


def _summary(study: Study, records: Sequence[dict[str, Any]]) -> str:
    """The shared report compares whole replies; this adds the speed of a token, which reply length does not change."""

    parts = []
    for variant in study.variants[1:]:
        speed = compare(records, variant.id, study.baseline.id)
        if speed is not None:
            parts.append(f"「{variant.title}」は{_ratio(speed)}")
    if not parts:
        return ""
    return f"1トークンの生成の速さは、「{study.baseline.title}」と比べて、{'、'.join(parts)}でした。かっこは95%の範囲です。"


def export(study: Study, records: Sequence[dict[str, Any]], folder: Path, date: str) -> None:
    """Write the shared result format (docs/operations/STUDY_REPORTS.md).

    Fields are copied by name, so replies, commands, paths and errors stay local.
    """

    if folder.exists():
        raise ValueError(f"{folder.name} exists; published results are not replaced")
    good = [record for record in records if "error" not in record]
    seen = {record["variant"] for record in good}
    if study.baseline.id not in seen:
        raise ValueError("no records of the baseline; is this the right --config?")
    used = {record["group"] for record in good}
    description = {
        "id": folder.name,
        "title": study.title,
        "date": date,
        "question": study.question,
        "summary": _summary(study, good),
        "baseline": study.baseline.id,
        "variants": {
            variant.id: {"title": variant.title, "description": variant.description}
            for variant in study.variants
            if variant.id in seen
        },
        "groups": {
            group: {"title": title, "description": description}
            for group, (title, description) in GROUPS.items()
            if group in used
        },
        "limits": list(study.limits),
        "environment": dict(study.environment),
        "left_out": len(records) - len(good),
    }
    trials = []
    for record in sorted(good, key=lambda item: (item["repeat"], item["problem"], item["variant"])):
        # Every repeat asks with new names and numbers, so to a reader it is a problem of its own.
        trial = {"problem": f"{record['problem']}-{record['repeat']}", "repeat": 0}
        trial.update({key: record[key] for key in ("group", "variant", "score")})
        trial["seconds"] = round(record["seconds"], 3)
        trial.update({key: record[key] for key in ("think_tokens", "output_tokens") if record.get(key) is not None})
        trials.append(trial)
    save_study(description, trials, folder)
