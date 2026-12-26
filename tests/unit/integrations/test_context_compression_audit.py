import sys
from pathlib import Path

from optimizer_platform.integrations.context_compression.audit import (
    CandidateSpec,
    CommandCompressionAdapter,
    not_run_candidate,
    run_candidate_audit,
)
from optimizer_platform.integrations.context_compression.fake import (
    FAKE_BASELINE,
    FAKE_CANDIDATE,
    FakeCompressionAdapter,
    fake_candidate_spec,
)


def test_candidate_payload_does_not_serialize_command_or_marker_values():
    spec = CandidateSpec(
        name="example",
        url="https://example.invalid/repo",
        commit="a" * 40,
        license="MIT",
        command=("tool", "--secret", "do-not-report"),
        must_keep={"task": b"do-not-report-marker"},
    )

    payload = str(spec.to_payload())

    assert "do-not-report" not in payload
    assert "command" not in payload


def test_fake_audit_measures_and_retrieves_original(tmp_path):
    baseline = FAKE_BASELINE
    spec = fake_candidate_spec()
    adapter = FakeCompressionAdapter(output=FAKE_CANDIDATE, recovered=baseline)

    result = run_candidate_audit(
        spec=spec,
        baseline=baseline,
        adapter=adapter,
        run_dir=tmp_path / "run",
    )

    assert result["status"] == "PASS"
    assert result["measurement"]["reduction_percent"] > 0
    assert result["retrieval"]["status"] == "PASS"
    assert result["retrieval"]["exact_match"] is True
    assert Path(result["execution"]["stdout_path"]).exists()
    assert "noise-line" not in str(result)


def test_not_run_candidate_is_explicit():
    spec = CandidateSpec(
        name="not-ready",
        url="https://example.invalid/repo",
        commit="b" * 40,
        license="MIT",
        status="NOT_RUN",
        reason="dependency not installed",
    )

    result = not_run_candidate(spec)

    assert result["status"] == "NOT_RUN"
    assert result["measurement"] is None
    assert result["reason"] == "dependency not installed"


def test_permission_error_is_inconclusive_not_a_crash(tmp_path):
    class DeniedAdapter:
        def compress(self, baseline, work_dir):
            raise PermissionError("network is disabled")

    spec = fake_candidate_spec()
    result = run_candidate_audit(
        spec=spec,
        baseline=FAKE_BASELINE,
        adapter=DeniedAdapter(),
        run_dir=tmp_path / "run",
    )

    assert result["status"] == "INCONCLUSIVE"
    assert result["reason"] == "PermissionError"


def test_declared_retrieval_without_command_is_inconclusive(tmp_path):
    spec = CandidateSpec(
        name="missing-retrieval-command",
        url="https://example.invalid/missing-retrieval-command",
        commit="d" * 40,
        license="NOT_APPLICABLE",
        command=(sys.executable, "-c", "import sys; print(sys.stdin.read().splitlines()[0])"),
        must_keep={"task": b"TASK-123"},
        retrievable=True,
        executable=True,
    )
    baseline = b"TASK-123\n" + b"noise\n" * 100

    result = run_candidate_audit(
        spec=spec,
        baseline=baseline,
        adapter=CommandCompressionAdapter(spec),
        run_dir=tmp_path / "missing-retrieval",
    )

    assert result["status"] == "PASS"
    assert result["retrieval"]["status"] == "INCONCLUSIVE"
    assert result["retrieval"]["reason"] == "retrieval command is not declared"
