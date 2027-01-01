import json
from pathlib import Path

import pytest

from optimizer_platform.integrations.adapters import catalog, choose
from optimizer_platform.integrations.adapters.__main__ import main
from optimizer_platform.integrations.adapters.choose import (
    ChoiceError,
    Profile,
    Task,
    Trial,
)

CONFIGS = Path(__file__).parents[4] / "configs/experiments/adapters"
BASE = Profile("base", "m", verified=True, tools=True, max_context=1000)
OTHER = Profile("other", "m-a", "a", 1.0, verified=True, tools=True, max_context=1000, fallback_profile="base")
CODE = Task("code")


def trials(profile, passed, seconds=10.0, split="search", count=100, seeds=(0,)):
    """`passed`: the first that many problems are solved."""
    return [
        Trial(profile, "code", "normal", f"{split}-{n}", seed, split, n < passed, seconds) for n in range(count) for seed in seeds
    ]


def pick(rows, task=CODE, profiles=(BASE, OTHER)):
    return choose.choose(task, profiles, rows)


def test_the_shipped_catalog_and_profiles_load():
    entries = catalog.load(CONFIGS / "catalog.toml")
    assert {entry.model for entry in entries} == {"qwen4-35b-a3b", "muse-glimmer-1.5-30b", "mistral-5-nano"}
    assert not next(entry for entry in entries if entry.id == "muse-caveman").alias
    assert choose.choose(CODE, choose.load_profiles(CONFIGS / "profiles.toml"), ()).profile == "swift-512k"


@pytest.mark.parametrize(
    "line",
    ['verdict = "best"', 'sha256 = "12"', 'file = "../x"', 'alias = "x"\nverdict = "skip"', "size_mb = 1", 'reason = ""'],
)
def test_a_bad_catalog_entry_is_refused(tmp_path, line):
    fields = {"id": '"a"', "model": '"mistral-5-nano"', "repo": '"o/r"', "verdict": '"usable"', "reason": '"why"'}
    for part in line.split("\n"):
        key, value = part.split(" = ")
        fields[key] = value
    path = tmp_path / "c.toml"
    path.write_text("[[adapters]]\n" + "\n".join(f"{key} = {value}" for key, value in fields.items()))
    with pytest.raises(catalog.CatalogError):
        catalog.load(path)


def test_downloads_leave_out_what_is_here():
    entries = catalog.load(CONFIGS / "catalog.toml")
    everything, total = catalog.downloads(entries)
    hermes = next(entry for entry in entries if entry.id == "muse-hermes-agent")
    rest, less = catalog.downloads(entries, [hermes.sha256])
    assert len(rest) == len(everything) - 1 and total - less == hermes.size


def test_without_trials_the_default_stays():
    assert pick([]).profile == "base"


def test_more_solved_problems_win():
    chosen = pick(trials("base", 50) + trials("other", 80))
    assert (chosen.profile, chosen.adapter_id, chosen.adapter_scale) == ("other", "a", 1.0)


def test_as_good_and_faster_wins_but_as_good_alone_does_not():
    assert pick(trials("base", 90) + trials("other", 90, seconds=5.0)).profile == "other"
    assert pick(trials("base", 90) + trials("other", 90)).profile == "base"
    assert pick(trials("base", 90) + trials("other", 80, seconds=5.0)).profile == "base"


def test_few_problems_or_repeated_seeds_are_not_evidence():
    few = trials("base", 0, count=20) + trials("other", 20, count=20)
    assert pick(few).profile == "base"
    seeds = range(10)
    assert pick(trials("base", 0, count=20, seeds=seeds) + trials("other", 20, count=20, seeds=seeds)).profile == "base"


def test_final_trials_never_choose():
    final = trials("base", 50, split="final") + trials("other", 80, split="final")
    assert pick(final).profile == "base"
    result = choose.report_final({("code", "normal"): "other"}, final, "base")
    assert result["code/normal"]["difference"] == pytest.approx(0.3)


@pytest.mark.parametrize(
    ("task", "changes"),
    [
        (Task("code", needs_tools=True), {"tools": False}),
        (Task("code", context_tokens=900), {"max_context": 800}),
        (Task("code", vram_free_mib=100), {"vram_mib": 200}),
        (Task("code"), {"vram_mib": 200}),
        (Task("code", language="ja"), {"languages": ("en",)}),
        (Task("code", failed_profiles=("other",)), {}),
        (Task("code"), {"verified": False}),
    ],
)
def test_an_unfit_profile_is_not_chosen(task, changes):
    other = Profile(**{**OTHER.__dict__, **changes})
    assert pick(trials("base", 10) + trials("other", 90), task, (BASE, other)).profile == "base"


def test_fallback_when_the_default_cannot_take_the_task():
    third = Profile("third", "t", verified=True, max_context=1000)
    base = Profile(**{**BASE.__dict__, "fallback_profile": "third"})
    assert pick([], Task("code", failed_profiles=("base",)), (base, OTHER, third)).profile == "third"
    with pytest.raises(ChoiceError):
        pick([], Task("code", context_tokens=5000))


def test_bad_trials_are_refused():
    same = trials("base", 1, count=1)
    with pytest.raises(ChoiceError, match="twice"):
        choose.check_trials(same + same)
    leaked = [Trial("base", "code", "normal", "p", 0, split, True, 1.0) for split in ("search", "final")]
    with pytest.raises(ChoiceError, match="both splits"):
        choose.check_trials(leaked)


def test_a_stage_never_breaks_a_tie_by_name():
    assert choose.advance({"a": (9, 10), "b": (5, 10), "c": (7, 10)}, 2) == (["a", "c"], "ranked")
    kept, why = choose.advance({name: (4, 4) for name in "abcdefgh"}, 3)
    assert len(kept) == 8 and why.startswith("no order")
    kept, why = choose.advance({"a": (9, 10), "b": (7, 10), "c": (7, 10), "d": (1, 10)}, 2)
    assert kept == ["a", "b", "c"] and "tie" in why
    with pytest.raises(ChoiceError):
        choose.advance({"a": (1, 2), "b": (1, 3)}, 1)


def test_a_quantile_needs_enough_samples():
    assert choose.quantile([1.0] * 4, 0.95) == {"value": None, "samples": 4}
    assert choose.quantile([float(n) for n in range(1, 101)], 0.95) == {"value": 95.0, "samples": 100}


def test_command_line(tmp_path, capsys):
    head = ["--catalog", str(CONFIGS / "catalog.toml")]
    assert main([*head, "list"]) == 0
    assert "muse-caveman" in capsys.readouterr().out
    assert main([*head, "downloads"]) == 0
    assert json.loads(capsys.readouterr().out)["total_bytes"] > 0
    assert main([*head, "check", "mistral-5-nano", str(tmp_path / "none.gguf")]) == 1
    capsys.readouterr()
    log = tmp_path / "trials.jsonl"
    log.write_text("\n".join(json.dumps(row.__dict__) for row in trials("swift-512k", 5)))
    command = ["choose", "--profiles", str(CONFIGS / "profiles.toml"), "--trials", str(log), "--task-class", "code"]
    assert main([*head, *command]) == 0
    assert json.loads(capsys.readouterr().out)["model_id"] == "swift-qwen4-35b-a3b-nvfp4-basalt-512k"
    log.write_text("{}")
    assert main([*head, *command]) == 2
