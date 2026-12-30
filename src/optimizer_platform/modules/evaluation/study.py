"""A published measurement: several variants solve the same problems, compared with a baseline.

A study is a folder with `study.json` (what was asked, in plain words) and `trials.jsonl` (one
line per attempt). Reading is strict, because these folders are committed to a public repository:
an unknown field, free text in a trial, a local path, an address or a key is an error.
"""

from __future__ import annotations

import json
import random
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from statistics import fmean
from typing import Any

RESAMPLES = 2000
MIN_PROBLEMS = 20  # with fewer problems a range says little, so no verdict is given
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
_IDS = ("problem", "group", "variant")
_NUMBERS = ("score", "seconds")
_COUNTS = ("think_tokens", "output_tokens")
_PRIVATE = {
    "a local path": re.compile(r"(?<![\w.])/(?:home|mnt|root|Users|tmp)/|\b[A-Za-z]:\\|~/"),
    "an e-mail address": re.compile(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", re.IGNORECASE),
    "a key": re.compile(r"\b(?:sk-|gh[pousr]_|github_pat_|hf_|AKIA|xox[bp]-)[A-Za-z0-9_-]{8,}"),
}


class StudyError(ValueError):
    pass


@dataclass(frozen=True)
class Label:
    title: str
    description: str = ""


@dataclass(frozen=True)
class Trial:
    problem: str
    group: str
    variant: str
    repeat: int
    score: float
    seconds: float
    think_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(frozen=True)
class Study:
    id: str
    title: str
    date: str
    question: str
    baseline: str
    variants: dict[str, Label]
    groups: dict[str, Label]
    limits: list[str]
    headline: str = ""
    summary: str = ""
    steps: list[Label] = field(default_factory=list)
    environment: dict[str, str] = field(default_factory=dict)
    left_out: int = 0  # attempts that ended with a server error and are not in the trials
    trials: list[Trial] = field(default_factory=list)


@dataclass(frozen=True)
class Comparison:
    """One variant against the baseline, on the problems both attempted."""

    variant: str
    problems: int
    attempts: int
    score: float
    seconds: float
    gain: float
    gain_95: tuple[float, float]
    ratio: float
    ratio_95: tuple[float, float]
    think_tokens: float | None
    output_tokens: float | None

    @property
    def enough(self) -> bool:
        return self.problems >= MIN_PROBLEMS

    @property
    def accuracy(self) -> int:
        """1 surely better, -1 surely worse, 0 not known."""
        return self.enough * ((self.gain_95[0] > 0) - (self.gain_95[1] < 0))

    @property
    def speed(self) -> int:
        """1 surely faster, -1 surely slower, 0 not known."""
        return self.enough * ((self.ratio_95[1] < 1) - (self.ratio_95[0] > 1))


def _refuse_private(text: str, where: str) -> None:
    for what, pattern in _PRIVATE.items():
        if pattern.search(text):
            raise StudyError(f"{where}: holds {what}")


def _labels(value: Any, where: str) -> dict[str, Label]:
    if not isinstance(value, dict) or not value:
        raise StudyError(f"{where}: must name at least one entry")
    for key in value:
        if not _ID.fullmatch(key):
            raise StudyError(f"{where}: bad id {key!r}")
    try:
        return {key: Label(**entry) for key, entry in value.items()}
    except TypeError as exc:
        raise StudyError(f"{where}: {exc}") from exc


def _trial(line: str, where: str) -> Trial:
    try:
        row = json.loads(line)
        trial = Trial(**row)
    except (TypeError, ValueError) as exc:
        raise StudyError(f"{where}: {exc}") from exc
    for name in _IDS:
        value = getattr(trial, name)
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise StudyError(f"{where}: bad {name} {value!r}")
    for name in (*_NUMBERS, "repeat", *_COUNTS):
        value = getattr(trial, name)
        if value is None and name in _COUNTS:
            continue
        kinds = (int, float) if name in _NUMBERS else int
        if isinstance(value, bool) or not isinstance(value, kinds) or not 0 <= value < 1e12:
            raise StudyError(f"{where}: bad {name} {value!r}")
    if trial.score > 1:
        raise StudyError(f"{where}: the score must be between 0 and 1")
    return trial


def load_study(folder: Path) -> Study:
    text = (folder / "study.json").read_text(encoding="utf-8")
    _refuse_private(text, f"{folder.name}/study.json")
    try:
        data = json.loads(text)
        data["variants"] = _labels(data.get("variants"), "variants")
        data["groups"] = _labels(data.get("groups"), "groups")
        data["steps"] = [Label(**step) for step in data.get("steps", [])]
        lines = (folder / "trials.jsonl").read_text(encoding="utf-8").splitlines()
        trials = [_trial(line, f"trials.jsonl:{n}") for n, line in enumerate(lines, 1)]
        study = Study(**data, trials=trials)
    except (TypeError, json.JSONDecodeError) as exc:
        raise StudyError(f"{folder.name}: {exc}") from exc
    if study.id != folder.name:
        raise StudyError(f"{folder.name}: the id is {study.id!r}, but must be the folder's name")
    if study.baseline not in {t.variant for t in trials}:
        raise StudyError(f"{folder.name}: no trial of the baseline {study.baseline!r}")
    seen: set[tuple[str, str, int]] = set()
    group_of: dict[str, str] = {}
    for t in trials:
        if t.variant not in study.variants or t.group not in study.groups:
            raise StudyError(f"{folder.name}: {t.variant}/{t.group} is not described")
        if group_of.setdefault(t.problem, t.group) != t.group:
            raise StudyError(f"{folder.name}: {t.problem} is in two groups")
        key = (t.problem, t.variant, t.repeat)
        if key in seen:
            raise StudyError(f"{folder.name}: {key} is there twice")
        seen.add(key)
    return study


def save_study(study: dict[str, Any], trials: Iterable[dict[str, Any]], folder: Path) -> Study:
    """Write a study and read it back, so that nothing unreadable or private stays on disk."""
    folder.mkdir(parents=True, exist_ok=True)
    paths = folder / "study.json", folder / "trials.jsonl"
    paths[0].write_text(json.dumps(study, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    paths[1].write_text("".join(json.dumps(t) + "\n" for t in trials), encoding="utf-8")
    try:
        return load_study(folder)
    except StudyError:
        for path in paths:
            path.unlink()
        raise


def _interval(values: list[float]) -> tuple[float, float]:
    values.sort()
    return values[int(len(values) * 0.025)], values[int(len(values) * 0.975) - 1]


def _mean(values: Iterable[int | None]) -> float | None:
    known = [v for v in values if v is not None]
    return fmean(known) if known else None


def compare(study: Study, group: str | None = None) -> dict[str, Comparison]:
    """Every variant against the baseline. The ranges resample whole problems, because repeats
    of one problem are not independent. With `group`, only that kind of problem and no ranges."""
    table: dict[str, dict[str, list[Trial]]] = defaultdict(lambda: defaultdict(list))
    for t in study.trials:
        if group is None or t.group == group:
            table[t.variant][t.problem].append(t)
    base = table.get(study.baseline, {})
    result = {}
    for variant in (v for v in study.variants if v in table):
        mine = table[variant]
        shared = [p for p in mine if p in base]
        if not shared:
            continue
        rows = [
            (
                fmean(t.score for t in mine[p]) - fmean(t.score for t in base[p]),
                fmean(t.seconds for t in mine[p]),
                fmean(t.seconds for t in base[p]),
            )
            for p in shared
        ]
        gain = fmean(r[0] for r in rows)
        ratio = sum(r[1] for r in rows) / max(1e-9, sum(r[2] for r in rows))
        gains, ratios = [gain], [ratio]
        if group is None and variant != study.baseline:
            rng = random.Random(0)
            gains, ratios = [], []
            for _ in range(RESAMPLES):
                picked = rng.choices(rows, k=len(rows))
                a, b, c = map(sum, zip(*picked, strict=True))
                gains.append(a / len(rows))
                ratios.append(b / max(1e-9, c))
        used = [t for p in shared for t in mine[p]]
        result[variant] = Comparison(
            variant=variant,
            problems=len(shared),
            attempts=len(used),
            score=fmean(fmean(t.score for t in mine[p]) for p in shared),
            seconds=fmean(r[1] for r in rows),
            gain=gain,
            gain_95=_interval(gains) if len(gains) > 1 else (gain, gain),
            ratio=ratio,
            ratio_95=_interval(ratios) if len(ratios) > 1 else (ratio, ratio),
            think_tokens=_mean(t.think_tokens for t in used),
            output_tokens=_mean(t.output_tokens for t in used),
        )
    return result
