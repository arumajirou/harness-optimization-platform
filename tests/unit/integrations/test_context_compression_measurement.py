import pytest

from optimizer_platform.integrations.context_compression.measurement import (
    measure_output,
)


def test_measurement_passes_only_with_smaller_output_and_all_markers():
    baseline = b"TASK-123\n" + b"x" * 100 + b"\nTraceback: boom\n"
    candidate = b"TASK-123\nTraceback: boom\n"

    result = measure_output(
        baseline,
        candidate,
        must_keep={"task_id": b"TASK-123", "traceback": b"Traceback: boom"},
        exit_code=0,
        duration_seconds=0.25,
    )

    assert result.status == "PASS"
    assert result.baseline_bytes == len(baseline)
    assert result.candidate_bytes == len(candidate)
    assert result.reduction_percent == pytest.approx(
        100 * (1 - len(candidate) / len(baseline))
    )
    assert [marker["label"] for marker in result.to_payload()["must_keep"]] == [
        "task_id",
        "traceback",
    ]
    assert all(marker["present"] for marker in result.to_payload()["must_keep"])
    assert result.duration_seconds == 0.25
    assert "x" * 20 not in str(result.to_payload())


def test_missing_marker_and_nonzero_exit_are_failures():
    result = measure_output(
        b"TASK-123\n" + b"x" * 100,
        b"short",
        must_keep={"task_id": b"TASK-123"},
        exit_code=7,
    )

    assert result.status == "FAIL"
    assert "missing_must_keep" in result.reasons
    assert "nonzero_exit" in result.reasons
    assert result.to_payload()["must_keep"] == [{"label": "task_id", "present": False}]


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"timed_out": True}, "timeout"),
        ({"output_capped": True}, "output_cap_exceeded"),
    ],
)
def test_execution_limits_are_not_success(kwargs, reason):
    result = measure_output(b"a" * 100, b"a", **kwargs)

    assert result.status == "FAIL"
    assert reason in result.reasons


def test_empty_baseline_is_inconclusive_not_a_percentage():
    result = measure_output(b"", b"")

    assert result.status == "INCONCLUSIVE"
    assert result.reduction_percent is None
    assert "empty_baseline" in result.reasons


def test_larger_candidate_fails_even_when_markers_survive():
    result = measure_output(
        b"TASK-123\nshort",
        b"TASK-123\n" + b"x" * 100,
        must_keep={"task_id": b"TASK-123"},
    )

    assert result.status == "FAIL"
    assert "no_byte_reduction" in result.reasons
    assert result.reduction_percent < 0
