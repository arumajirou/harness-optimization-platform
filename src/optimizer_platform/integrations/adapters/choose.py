"""Choose model, adapter and thinking for a task from measured trials; staged search that never invents a winner.

The rule is a baseline for a learned router later: stay with the default profile unless another one was measured to be
better, or as good and clearly faster, on the same problems. Trials carry a split. Choices use "search" only; "final"
is for reporting, so that a number from tuning is never shown as the performance to expect.
"""

from __future__ import annotations

import json
import math
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from statistics import NormalDist, fmean
from typing import Any

SPLITS = ("search", "final")
MIN_PAIRS = 60
MARGIN = 0.05  # how much worse "as good" may be, with confidence
FASTER = 0.9  # mean time against the default's
ERROR = 0.05


class ChoiceError(ValueError):
    """The profiles or the trials cannot be used."""


@dataclass(frozen=True)
class Profile:
    id: str
    model_id: str
    adapter_id: str | None = None
    adapter_scale: float | None = None
    reasoning_effort: str | None = None  # None leaves the depth to the thinking-depth plugin
    reasoning_budget: int | None = None
    engine_profile: str = "default"
    fallback_profile: str | None = None
    verified: bool = False  # loads and answers on the real computer
    tools: bool = False
    max_context: int = 0
    vram_mib: int = 0  # what the profile needs beyond the default one
    languages: tuple[str, ...] = ()  # empty: all


@dataclass(frozen=True)
class Task:
    task_class: str
    language: str = "ja"
    difficulty: str = "normal"
    context_tokens: int = 0
    needs_tools: bool = False
    vram_free_mib: int | None = None
    failed_profiles: tuple[str, ...] = ()


@dataclass(frozen=True)
class Trial:
    profile: str
    task_class: str
    difficulty: str
    problem: str
    seed: int
    split: str
    passed: bool
    seconds: float
    joules: float | None = None


@dataclass(frozen=True)
class Choice:
    model_id: str
    adapter_id: str | None
    adapter_scale: float | None
    reasoning_effort: str | None
    reasoning_budget: int | None
    engine_profile: str
    fallback_profile: str | None
    profile: str
    reason: str


def load_profiles(path: Path) -> tuple[Profile, ...]:
    """The first profile is the default one."""

    try:
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        rows = [Profile(**{**item, "languages": tuple(item.get("languages", ()))}) for item in raw["profiles"]]
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
        raise ChoiceError(f"{Path(path).name}: {exc}") from exc
    ids = {row.id for row in rows}
    if not rows or len(ids) != len(rows):
        raise ChoiceError("profiles need at least one entry and distinct ids")
    for row in rows:
        if row.fallback_profile is not None and row.fallback_profile not in ids - {row.id}:
            raise ChoiceError(f"{row.id}: unknown fallback {row.fallback_profile}")
        if (row.adapter_id is None) != (row.adapter_scale is None):
            raise ChoiceError(f"{row.id}: an adapter and its scale go together")
    if not rows[0].verified:
        raise ChoiceError("the default profile must be verified")
    return tuple(rows)


def load_trials(path: Path) -> tuple[Trial, ...]:
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        trials = tuple(Trial(**json.loads(line)) for line in lines if line.strip())
    except (json.JSONDecodeError, TypeError) as exc:
        raise ChoiceError(f"{Path(path).name}: {exc}") from exc
    check_trials(trials)
    return trials


def check_trials(trials: Iterable[Trial]) -> None:
    splits: dict[str, set[str]] = defaultdict(set)
    seen = set()
    for trial in trials:
        if trial.split not in SPLITS or type(trial.passed) is not bool or not trial.seconds > 0:
            raise ChoiceError(f"{trial.problem}: a bad trial")
        key = (trial.profile, trial.problem, trial.seed, trial.split)
        if key in seen:
            raise ChoiceError(f"{trial.problem}: the same trial twice")
        seen.add(key)
        splits[trial.split].add(trial.problem)
    shared = splits["search"] & splits["final"]
    if shared:
        raise ChoiceError(f"{len(shared)} problems are in both splits")


@dataclass(frozen=True)
class Comparison:
    pairs: int
    problems: int
    difference: float  # pass rate minus the default's
    low: float
    high: float
    time_ratio: float


def compare(trials: Iterable[Trial], profile: str, default: str, confidence: float = 1 - ERROR) -> Comparison | None:
    """Pass rate and time on the same problems and seeds; the interval counts problems, not repeated seeds."""

    by_profile: dict[str, dict[tuple[str, int], Trial]] = {profile: {}, default: {}}
    for trial in trials:
        if trial.profile in by_profile:
            by_profile[trial.profile][trial.problem, trial.seed] = trial
    keys = by_profile[profile].keys() & by_profile[default].keys()
    if not keys or profile == default:
        return None
    changes: dict[str, list[int]] = defaultdict(list)
    for key in keys:
        changes[key[0]].append(by_profile[profile][key].passed - by_profile[default][key].passed)
    means = [fmean(values) for values in changes.values()]
    count, centre = len(means), fmean(means)
    # One imagined win and one loss keep the interval open when all pairs agree.
    spread = (math.fsum((value - centre) ** 2 for value in means) + 2) / (count + 2)
    half = NormalDist().inv_cdf(confidence) * math.sqrt(spread / count)
    ratio = math.fsum(by_profile[profile][k].seconds for k in keys) / math.fsum(by_profile[default][k].seconds for k in keys)
    return Comparison(len(keys), count, centre, centre - half, centre + half, ratio)


def unfit(profile: Profile, task: Task) -> str | None:
    """Why the profile cannot take the task, or None."""

    if not profile.verified:
        return "not verified on the real computer"
    if profile.id in task.failed_profiles:
        return "failed on this task before"
    if task.needs_tools and not profile.tools:
        return "no tool use"
    if task.context_tokens > profile.max_context:
        return "context too long"
    if profile.languages and task.language not in profile.languages:
        return "other language"
    if profile.vram_mib and (task.vram_free_mib is None or task.vram_free_mib < profile.vram_mib):
        return "not enough free VRAM"
    return None


def choose(task: Task, profiles: Sequence[Profile], trials: Iterable[Trial]) -> Choice:
    fit = [profile for profile in profiles if unfit(profile, task) is None]
    if not fit:
        raise ChoiceError("no profile can take this task: " + "; ".join(f"{p.id}: {unfit(p, task)}" for p in profiles))
    default = fit[0]
    if default.id != profiles[0].id:
        named = profiles[0].fallback_profile
        default = next((profile for profile in fit if profile.id == named), default)
    relevant = [t for t in trials if t.split == "search" and (t.task_class, t.difficulty) == (task.task_class, task.difficulty)]
    # Many candidates find a lucky one more often, so each has to pass a stricter bar.
    confidence = 1 - ERROR / max(1, len(fit) - 1)
    best, reason, rank = default, "the default: nothing was measured to be better for this kind of task", (0, 0.0)
    for profile in fit:
        found = compare(relevant, profile.id, default.id, confidence)
        if found is None or found.problems < MIN_PAIRS:
            continue
        if found.low > 0:
            key, why = (2, found.difference), f"more problems solved: {found.difference:+.1%} on {found.problems} problems"
        elif found.low > -MARGIN and found.time_ratio < FASTER:
            key, why = (
                (1, -found.time_ratio),
                f"as good and faster: {found.time_ratio:.2f}x the time on {found.problems} problems",
            )
        else:
            continue
        if key > rank:
            best, reason, rank = profile, why, key
    fields = asdict(best)
    names = Choice.__dataclass_fields__.keys() - {"profile", "reason"}
    return Choice(**{name: fields[name] for name in names}, profile=best.id, reason=reason)


def report_final(tasks_to_choice: dict[tuple[str, str], str], trials: Iterable[Trial], default: str) -> dict[str, Any]:
    """The chosen profiles against the default on problems no choice has seen."""

    final = [trial for trial in trials if trial.split == "final"]
    out: dict[str, Any] = {}
    for (task_class, difficulty), profile in sorted(tasks_to_choice.items()):
        rows = [t for t in final if (t.task_class, t.difficulty) == (task_class, difficulty)]
        found = compare(rows, profile, default)
        same = sum(t.profile == default for t in rows) if profile == default else 0
        out[f"{task_class}/{difficulty}"] = {"profile": profile} | (asdict(found) if found else {"pairs": same})
    return out


def advance(results: dict[str, tuple[int, int]], keep: int) -> tuple[list[str], str]:
    """Successive halving: which candidates go to the next stage, from (passed, trials) of the same problems.

    Everything that ties with the last place goes on too. A tie is never broken by name.
    """

    if keep < 1 or not results or len({trials for _, trials in results.values()}) != 1 or min(results.values())[1] < 1:
        raise ChoiceError("a stage needs the same number of trials for every candidate")
    ordered = sorted(results, key=lambda name: (-results[name][0], name))
    if len(ordered) <= keep:
        return ordered, "all go on"
    bar = results[ordered[keep - 1]][0]
    chosen = [name for name in ordered if results[name][0] >= bar]
    if len(chosen) == len(ordered) and results[ordered[0]][0] == bar:
        return chosen, "no order: every candidate has the same result, so harder problems are needed"
    return chosen, "a tie at the last place: more than asked go on" if len(chosen) > keep else "ranked"


def quantile(values: Sequence[float], q: float) -> dict[str, float | int | None]:
    """A quantile with its sample count; None when the sample is too small to hold it."""

    count = len(values)
    if count * (1 - q) < 5:
        return {"value": None, "samples": count}
    return {"value": sorted(values)[math.ceil(q * count) - 1], "samples": count}
