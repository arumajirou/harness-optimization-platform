"""Published studies: strict reading, and what the comparison may claim."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from optimizer_platform.interfaces.cli import study as cli
from optimizer_platform.modules.evaluation.study import (
    StudyError,
    compare,
    load_study,
    save_study,
)

RESULTS = Path(__file__).resolve().parents[3] / "results"
STUDY: dict[str, Any] = {
    "id": "20261229-demo",
    "title": "例",
    "date": "2026-12-29",
    "question": "どちらが速いか",
    "baseline": "a",
    "variants": {"a": {"title": "今のまま"}, "b": {"title": "新しい案"}},
    "groups": {"g": {"title": "計算"}},
    "limits": ["例です。"],
}


def trial(n: int, variant: str, score: float = 1.0, seconds: float = 1.0, **more: Any) -> dict:
    row = {"problem": f"p-{n}", "group": "g", "variant": variant, "repeat": 0}
    return {**row, "score": score, "seconds": seconds, **more}


def both(count: int, score: Any, seconds: Any) -> list[dict]:
    """The baseline is right on every second problem and always takes 2 seconds."""
    rows = [trial(n, "a", n % 2, 2.0) for n in range(count)]
    return rows + [trial(n, "b", score(n), seconds(n)) for n in range(count)]


def test_sure_differences_are_told_from_unknown_ones(tmp_path: Path) -> None:
    rows = both(40, lambda n: 1.0, lambda n: 1.0 + n % 3 / 10)
    row = compare(save_study(STUDY, rows, tmp_path / STUDY["id"]))["b"]
    assert (row.gain, row.accuracy, row.speed) == (0.5, 1, 1)
    rows = both(40, lambda n: (n + (n < 2)) % 2, lambda n: 1.0 if n % 2 else 3.0)
    row = compare(save_study(STUDY, rows, tmp_path / STUDY["id"]))["b"]
    assert (row.accuracy, row.speed) == (0, 0)


def test_few_problems_never_give_a_verdict(tmp_path: Path) -> None:
    rows = both(6, lambda n: 1.0, lambda n: 0.1)
    row = compare(save_study(STUDY, rows, tmp_path / STUDY["id"]))["b"]
    assert row.gain_95[0] >= 0 and (row.accuracy, row.speed) == (0, 0)


def test_only_shared_problems_count(tmp_path: Path) -> None:
    rows = [*both(4, lambda n: 1.0, lambda n: 1.0), trial(99, "b", 0.0, 500.0)]
    row = compare(save_study(STUDY, rows, tmp_path / STUDY["id"]))["b"]
    assert (row.problems, row.score, row.seconds) == (4, 1.0, 1.0)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"reply": "the model's text"}, "reply"),
        ({"problem": "/home/someone/file"}, "bad problem"),
        ({"score": 2.0}, "between 0 and 1"),
        ({"score": True}, "bad score"),
        ({"seconds": float("nan")}, "bad seconds"),
        ({"variant": "zz"}, "not described"),
        ({"group": "zz"}, "not described"),
    ],
)
def test_bad_trials_are_refused_and_removed(tmp_path: Path, change: dict, message: str) -> None:
    folder = tmp_path / STUDY["id"]
    with pytest.raises(StudyError, match=message):
        save_study(STUDY, [trial(0, "a"), {**trial(1, "a"), **change}], folder)
    assert not list(folder.iterdir())


@pytest.mark.parametrize(
    "text",
    ["/mnt/e/env/x", "C:\\Users\\x", "~/logs", "someone@example.com", "hf_abcdefghijkl", "/tmp/x"],
)
def test_private_text_is_refused(tmp_path: Path, text: str) -> None:
    with pytest.raises(StudyError, match="holds"):
        save_study({**STUDY, "question": f"見る {text}"}, [trial(0, "a")], tmp_path / STUDY["id"])


def test_a_repeated_trial_and_a_wrong_folder_are_refused(tmp_path: Path) -> None:
    with pytest.raises(StudyError, match="twice"):
        save_study(STUDY, [trial(0, "a"), trial(0, "a")], tmp_path / STUDY["id"])
    with pytest.raises(StudyError, match="folder's name"):
        save_study(STUDY, [trial(0, "a")], tmp_path / "other")


def test_reports_and_index_are_written(tmp_path: Path, capsys: Any) -> None:
    save_study(STUDY, both(4, lambda n: 1.0, lambda n: 1.0), tmp_path / STUDY["id"])
    assert cli.main(["check", str(tmp_path)]) == 0
    assert cli.main(["report", str(tmp_path)]) == 0
    assert "新しい案" in (tmp_path / STUDY["id"] / "report.html").read_text()
    assert f"{STUDY['id']}/report.html" in (tmp_path / "index.html").read_text()
    (tmp_path / STUDY["id"] / "trials.jsonl").write_text(json.dumps({"x": 1}) + "\n")
    assert cli.main(["check", str(tmp_path)]) == 1


@pytest.mark.parametrize("folder", sorted(p.parent.name for p in RESULTS.glob("*/study.json")))
def test_committed_results_can_be_published(folder: str) -> None:
    load_study(RESULTS / folder)
    assert (RESULTS / folder / "report.html").exists()
