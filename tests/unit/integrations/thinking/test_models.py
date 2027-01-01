"""Two models on the same problems, with a stand-in for the server."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from test_thinking import Fake, fake  # noqa: F401  (a fixture)

from optimizer_platform.integrations.speculation.config import Study, load
from optimizer_platform.integrations.thinking import __main__ as cli
from optimizer_platform.integrations.thinking import models
from optimizer_platform.modules.evaluation.study import load_study

CONFIG = Path(__file__).parents[4] / "configs/experiments/speculation/models.toml"


@pytest.fixture
def study(fake: Fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Study:  # noqa: F811
    for name in ("a.basalt", "b.basalt"):
        (tmp_path / name).touch()
    text = CONFIG.read_text().replace("port = 18932", f"port = {fake.url.rsplit(':', 1)[1]}")
    config = tmp_path / "models.toml"
    config.write_text(text)
    monkeypatch.setattr(cli, "available", lambda language: "")
    env = {
        "SPEED_BASALT": str(tmp_path),
        "SPEED_PACK": str(tmp_path / "a.basalt"),
        "SPEED_PACK_CAP": str(tmp_path / "b.basalt"),
    }
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return load(config)


@pytest.fixture
def started(fake: Fake, monkeypatch: pytest.MonkeyPatch) -> list[str]:  # noqa: F811
    names: list[str] = []

    @contextmanager
    def running(variant: Any, port: int, log: Path, timeout: float) -> Iterator[None]:
        names.append(variant.id)
        extra = "" if variant.id == "swift" else "more words of thinking "
        fake.script = lambda body: (f"{extra}why</think>\n\nANSWER: 5", "stop")
        yield

    monkeypatch.setattr(models.server, "running", running)
    return names


def go(study: Study, out: Path, minutes: float = 5, **changes: Any) -> bool:
    options: dict[str, Any] = {"efforts": ["low", "xhigh"], "seeds": [1, 2], "per_category": 1, "public": []}
    return models.run(study, out, minutes=minutes, check_gpu=False, **{**options, **changes})


def test_models_get_the_same_problems_in_alternating_order(study: Study, started: list[str], tmp_path: Path) -> None:
    out = tmp_path / "run"
    assert go(study, out)
    assert started == ["swift", "thinkingcap", "thinkingcap", "swift"]
    same = [(out / f"{name}-xhigh-2/problems.jsonl").read_text() for name in ("swift", "thinkingcap")]
    assert same[0] == same[1]
    assert go(study, out) and len(started) == 4  # finished parts do not run again


def test_report_and_export_compare_the_models(study: Study, started: list[str], tmp_path: Path) -> None:
    out = tmp_path / "run"
    go(study, out)
    records, errors, _ = models.collect(study, out, "low")
    assert (len(records), errors) == (24, 0)
    assert {r["think_tokens"] for r in records if r["mode"] == "swift"} == {1}
    assert {r["think_tokens"] for r in records if r["mode"] == "thinkingcap"} == {5}
    text = models.write_report(study, out)
    assert "ThinkingCap-Qwen4" in text and text.count("# 思考方式の比較\n") == 2
    folder = tmp_path / "results/20261229-models"
    words = ["--config", str(tmp_path / "models.toml"), "export", "--out", str(out)]
    assert models.main([*words, "--effort", "low", "--study", str(folder)]) == 0
    saved = load_study(folder)
    assert saved.baseline == "swift" and set(saved.variants) == {"swift", "thinkingcap"}
    assert saved.question == study.question and len(saved.trials) == 24


def test_a_resume_with_another_model_setup_is_refused(study: Study, started: list[str], tmp_path: Path) -> None:
    out = tmp_path / "run"
    go(study, out, seeds=[1])
    (out / "swift-low-1/done").unlink()
    shutil.copy(CONFIG, tmp_path / "other.toml")
    changed = CONFIG.read_text().replace('"--kv" = "int8"', '"--kv" = "nvfp4"')
    (tmp_path / "other.toml").write_text(changed.replace("18932", str(study.port)))
    with pytest.raises(SystemExit, match="model"):
        go(load(tmp_path / "other.toml"), out, seeds=[1])


def test_time_up_and_missing_file_and_busy_gpu(
    study: Study, started: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not go(study, tmp_path / "late", minutes=-1) and not started
    monkeypatch.setattr(models.server, "wait_for_gpu", lambda *args: False)
    with pytest.raises(models.RunFailed, match="GPU"):
        models.run(study, tmp_path / "g", efforts=["low"], seeds=[1], per_category=1, public=[], minutes=1)
    (tmp_path / "b.basalt").unlink()
    with pytest.raises(models.RunFailed, match="thinkingcap: no model file"):
        go(study, tmp_path / "m")
    assert not started
