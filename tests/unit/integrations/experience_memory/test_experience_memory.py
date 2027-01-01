from __future__ import annotations

import os
import sqlite3
import stat
from pathlib import Path

import pytest

from optimizer_platform.integrations.experience_memory import memory
from optimizer_platform.integrations.experience_memory.replay import Attempt, replay

GREEN = """STATUS: FAILED
TASK: T-1
CHANGED_FILES: src/a.py
COMMAND: pytest -q -p no:cacheprovider tests/test_a.py
EXIT_CODE: 1
BLOCKER: none
TEST_TAIL:
    def test_a() -> None:
>       assert row["unique"] == {want}
E       assert np.int64(1) == {want}
E        +  where 1 = <Row object at 0x7f{address}>
tests/test_a.py:{line}: AssertionError
FAILED tests/test_a.py::test_a - assert np.int64(1) == {want}
1 failed in {seconds}s
"""


def report(want: int = 2, address: str = "aa01", line: int = 9, seconds: str = "0.31") -> str:
    return GREEN.format(want=want, address=address, line=line, seconds=seconds)


@pytest.fixture
def store(tmp_path: Path) -> memory.ExperienceMemory:
    return memory.ExperienceMemory(tmp_path / "private" / "experience.sqlite3")


def fail(store: memory.ExperienceMemory, text: str, **changed: object) -> bool:
    values: dict[str, object] = {"run": "r1", "task": "T-1", "stage": "green", "attempt": 1}
    values |= {"given": "card and test"} | changed
    return store.record(report=text, passed=False, **values)  # type: ignore[arg-type]


def test_layout_and_timing_do_not_change_the_signature() -> None:
    first = memory.signature(report())
    assert first == memory.signature(report(address="bb02", line=40, seconds="1.20"))
    assert first != memory.signature(report(want=3))


def test_signature_of_lint_scope_and_red_reports() -> None:
    lint = "COMMAND: ruff check src/a.py\nEXIT_CODE: 1\nBLOCKER: none\nTEST_TAIL:\n{}"
    one = memory.signature(lint.format("src/a.py:3:5: B905 `zip()` without `strict=`"))
    assert one == memory.signature(lint.format("src/a.py:8:9: B905 `zip()` without `strict=`"))
    assert one != memory.signature(lint.format("src/a.py:3:5: E741 Ambiguous name"))
    scope = "COMMAND: none\nBLOCKER: changed files outside allowed_paths: src/{}.py"
    assert memory.signature(scope.format("b")) != memory.signature(scope.format("c"))
    red = "STATUS: FAILED\nPROBLEMS:\n- {}\n"
    assert memory.signature(red.format("draft is missing")) != memory.signature(
        red.format("the test file has more than 200 lines")
    )


def test_text_without_known_lines_still_has_its_own_signature() -> None:
    assert memory.signature("Killed") != memory.signature("Segmentation fault")
    assert memory.signature("") == ""


def test_the_same_failure_twice_in_a_row_means_stop(store: memory.ExperienceMemory) -> None:
    assert fail(store, report()) is False
    assert fail(store, report(line=12), attempt=2) is True


def test_another_failure_in_between_is_progress(store: memory.ExperienceMemory) -> None:
    assert fail(store, report(want=2)) is False
    assert fail(store, report(want=3), attempt=2) is False
    assert fail(store, report(want=2), attempt=3) is False


def test_an_earlier_run_counts_only_for_the_same_card_text(store: memory.ExperienceMemory) -> None:
    assert fail(store, report()) is False
    assert fail(store, report(), run="r2", given="repaired card") is False
    assert fail(store, report(), run="r2", task="T-2") is False
    assert fail(store, report(), run="r2", stage="red") is False
    assert fail(store, report(), run="r3", given="repaired card") is True


def test_a_pass_ends_the_series(store: memory.ExperienceMemory) -> None:
    fail(store, report())
    store.record("r1", "T-1", "green", 2, "card and test", "", passed=True)
    assert fail(store, report(), run="r2") is False


def test_an_unreadable_failure_never_stops_the_batch(store: memory.ExperienceMemory) -> None:
    assert fail(store, "") is False
    assert fail(store, "", attempt=2) is False


def test_recall_names_earlier_failures_of_the_same_text_only(
    store: memory.ExperienceMemory,
) -> None:
    assert store.recall("T-1", "green", "card and test") == ""
    fail(store, report(), model="local/a")
    fail(store, report(), run="r2", model="local/b")
    text = store.recall("T-1", "green", "card and test")
    assert "2 attempts" in text and "np.int64(1) == 2" in text
    assert "may be wrong" in text
    assert len(text) <= memory.MAX_RECALL_CHARS
    assert store.recall("T-1", "green", "repaired card") == ""
    assert store.recall("T-2", "green", "card and test") == ""


def test_secrets_and_home_paths_are_not_stored(
    store: memory.ExperienceMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", "/home/someone")
    fail(
        store,
        "COMMAND: pytest -q t.py\nE   ValueError: password=hunter2 in /home/someone/x.py\n"
        "E   OperationalError: postgresql://loto:hunter3@127.0.0.1/loto\n",
    )
    dumped = "\n".join(sqlite3.connect(store.path).iterdump())
    assert "ValueError" in dumped and "~/x.py" in dumped
    for word in ("hunter2", "hunter3", "someone"):
        assert word not in dumped


def test_the_database_is_private(store: memory.ExperienceMemory) -> None:
    fail(store, report())
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    # A setgid tmp root makes children inherit the setgid bit; assert the
    # permission bits only, as test_context_guard.py does.
    assert os.stat(store.path.parent).st_mode & 0o777 == 0o700


def test_command_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "given.md").write_text("card", encoding="utf-8")
    (tmp_path / "check.txt").write_text(report(), encoding="utf-8")
    base = ["--db", str(tmp_path / "m" / "e.sqlite3")]
    where = ["T-1", "green", "--given", str(tmp_path / "given.md")]
    failed = [*base, "record", *where, "--report", str(tmp_path / "check.txt"), "--run", "r"]
    assert memory.main([*failed, "--attempt", "1"]) == 0
    assert memory.main([*failed, "--attempt", "2"]) == memory.STOP
    assert memory.main([*base, "recall", *where]) == 0
    assert "2 attempts" in capsys.readouterr().out
    assert memory.main([*failed, "--attempt", "3", "--passed"]) == 0
    assert memory.main([*base, "stats"]) == 0
    assert "green: attempts=3 failed=2 repeated=1" in capsys.readouterr().out


def attempt(number: int, text: str, passed: bool = False, **changed: object) -> Attempt:
    values: dict[str, object] = {"run": "r", "task": "T-1", "stage": "green", "given": "x"}
    return Attempt(attempt=number, report=text, passed=passed, seconds=100.0, **(values | changed))  # type: ignore[arg-type]


def test_replay_counts_saved_attempts_and_lost_passes(tmp_path: Path) -> None:
    a, b = report(want=2), report(want=3)
    rows = [
        *[attempt(n, a) for n in (1, 2, 3)],  # stops after 2: saves 1
        attempt(1, a, task="T-2"),
        attempt(2, a, task="T-2"),
        attempt(3, "", passed=True, task="T-2"),  # stops after 2: loses this pass
        attempt(1, a, task="T-3"),
        attempt(2, b, task="T-3"),
        attempt(3, "", passed=True, task="T-3"),  # progress: untouched
    ]
    result = replay(rows, tmp_path / "replay.sqlite3")
    assert result["attempts"] == 9
    assert result["saved_attempts"] == 2
    assert result["saved_seconds"] == 200.0
    assert result["lost_passes"] == ["r/T-2/green"]
    assert result["kept_passes"] == 1
