"""Turn a finished run into a study: numbers only, without the texts the model wrote."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from optimizer_platform.modules.evaluation.study import Study, save_study

from .modes import ModeSet
from .report import language_text, languages

GROUPS = {
    "calc": ("計算", "足し算、掛け算、余りなどを9回続ける。"),
    "trace": ("手順の追跡", "短いプログラムを読み、何が表示されるかを当てる。"),
    "logic": ("論理パズル", "手がかりから、6人の順位を決める。"),
    "gate": ("条件の判定", "12件の記録のうち、合格の条件を満たす件数を数える。"),
    "plan": ("計画", "限られた時間で、価値の合計が最大になる仕事の組を選ぶ。"),
    "dates": ("日付", "休みの日を除いて、何日後かを数える。"),
    "gsm8k": ("文章題", "小学校の算数の文章題(公開問題 GSM8K)。"),
    "math500": ("難しい数学", "数学の大会レベルの問題(公開問題 MATH-500 の難しいもの)。"),
    "code": ("プログラム作り", "説明どおりに動く関数を書く(公開問題 HumanEval)。"),
}
QUESTION = (
    "AIは答える前に、頭の中のメモのような文章を書いて考えます。長く考えるほど時間がかかります。"
    "この「考え方」を変えると、速さと正しさがどう変わるかを調べました。"
)
LIMITS = [
    "短い問題で測った結果です。実際の開発作業でも同じになるとは限りません。",
    "このAIと、この設定での結果です。ほかのAIには当てはまらないことがあります。",
]


def export(
    records: Iterable[dict[str, Any]],
    errors: int,
    meta: dict[str, Any],
    modes: ModeSet,
    folder: Path,
    title: str,
    question: str = QUESTION,
) -> Study:
    """`folder` is results/YYYYMMDD-NAME; its name becomes the id and gives the date."""
    rows = list(records)
    used = [m for m in modes.modes if any(r["mode"] == m for r in rows)]
    # The language of the thinking matters only where the languages are what is compared.
    natural = set(modes.groups.get("natural", []))
    natural = natural if natural & set(used) - {modes.baseline} else set()
    variants = {}
    for mode in used:
        text = modes.modes[mode].description
        if mode in natural:
            said = languages([r for r in rows if r["mode"] == mode])
            text += f"実際に使った言葉: {language_text(said)}。"
        variants[mode] = {"title": modes.modes[mode].title, "description": text}
    found = dict.fromkeys(r["category"] for r in rows)
    day = date.fromisoformat(folder.name[:8]).isoformat()
    facts = {
        "AIモデル": meta.get("model"),
        "思考の深さの設定": meta.get("effort"),
        "思考の上限": f"{meta['think_tokens']:,}トークン" if meta.get("think_tokens") else None,
        "問題を選ぶ乱数の種": meta.get("seed"),
        "方式の定義の指紋(SHA-256)": meta.get("modes_sha256"),
        "問題の指紋(SHA-256)": meta.get("problems_sha256"),
    }
    study = {
        "id": folder.name,
        "title": title,
        "date": day,
        "question": question,
        "baseline": modes.baseline,
        "variants": variants,
        "groups": {
            g: {"title": GROUPS[g][0], "description": GROUPS[g][1]} if g in GROUPS else {"title": g}
            for g in found
        },
        "limits": LIMITS,
        "environment": {k: str(v) for k, v in facts.items() if v not in (None, "", "-")},
        "left_out": errors,
    }
    trials = (
        {
            "problem": r["problem"],
            "group": r["category"],
            "variant": r["mode"],
            "repeat": r["repeat"],
            "score": float(r["correct"]),
            "seconds": round(r["seconds"], 3),
            "think_tokens": r["think_tokens"],
            "output_tokens": r["output_tokens"],
        }
        for r in rows
    )
    return save_study(study, trials, folder)
