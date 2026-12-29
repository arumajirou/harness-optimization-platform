"""AS06 telemetry/checkpoint tests: overlap math, redaction, atomic
checkpoint round-trip, quarantine-on-resume (no duplicate side effects)."""

from optimizer_platform.modules.pipeline.telemetry import (
    CheckpointStore,
    Span,
    overlap_between,
    redact,
    spans_overlap,
)


def test_overlap_math():
    gpu = Span("c", "gpu", 2.0, 5.0)
    cpu = Span("d", "cpu", 2.0, 4.0)
    other = Span("e", "none", 5.0, 6.0)
    assert spans_overlap(gpu, cpu) == 2.0
    assert spans_overlap(gpu, other) == 0.0
    assert overlap_between([gpu, cpu, other], "gpu", "cpu") == 2.0


def test_redaction_reuses_memory_pattern():
    assert "hunter2" not in redact("password=hunter2 in /x")
    assert "[redacted]" in redact("password=hunter2")


def test_checkpoint_atomic_roundtrip(tmp_path):
    store = CheckpointStore(tmp_path / "ckpt" / "run.json")
    spans = [Span("a", "cpu", 0.0, 2.0)]
    store.save("r1", {"a": "SUCCEEDED", "b": "RUNNING"}, spans)
    payload = store.load()
    assert payload["run_id"] == "r1"
    assert payload["states"]["b"] == "RUNNING"
    assert payload["spans"][0]["name"] == "a"
    # no temp files left behind (atomic replace)
    leftovers = [
        p for p in (tmp_path / "ckpt").iterdir() if p.name.startswith(".ckpt-")
    ]
    assert leftovers == []


def test_resume_quarantines_running_work(tmp_path):
    store = CheckpointStore(tmp_path / "ckpt.json")
    store.save(
        "r2", {"a": "SUCCEEDED", "b": "RUNNING", "c": "PENDING", "d": "VERIFYING"}
    )
    resumed = store.resume_states(store.load())
    assert resumed["a"] == "SUCCEEDED"  # replayed, not re-executed
    assert resumed["b"] == "QUARANTINED"
    assert resumed["c"] == "PENDING"
    assert resumed["d"] == "QUARANTINED"
