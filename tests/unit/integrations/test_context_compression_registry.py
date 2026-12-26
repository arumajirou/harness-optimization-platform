import sys

from optimizer_platform.integrations.context_compression.audit import (
    CandidateSpec,
    CommandCompressionAdapter,
    run_candidate_audit,
)
from optimizer_platform.integrations.context_compression.registry import candidate_specs


def test_registry_pins_eight_candidates_without_enabling_unreviewed_execution():
    specs = candidate_specs()

    assert [spec.name for spec in specs] == [
        "rtk",
        "headroom",
        "context-mode",
        "claude-mem",
        "billion-context",
        "tare",
        "context-compress",
        "lclm",
    ]
    assert all(len(spec.commit) == 40 for spec in specs)
    assert all(not spec.executable for spec in specs)
    assert next(spec for spec in specs if spec.name == "lclm").status == "INCONCLUSIVE"


def test_command_adapter_runs_real_argv_and_stdin_stdout_contract(tmp_path):
    spec = CandidateSpec(
        name="local-test-double",
        url="https://example.invalid/local-test-double",
        commit="c" * 40,
        license="NOT_APPLICABLE",
        command=(
            sys.executable,
            "-c",
            "import sys; data=sys.stdin.read(); sys.stdout.write(data.splitlines()[0] + '\\n')",
        ),
        must_keep={"task": b"TASK-123"},
        executable=True,
    )
    baseline = b"TASK-123\n" + b"noise\n" * 100

    result = run_candidate_audit(
        spec=spec,
        baseline=baseline,
        adapter=CommandCompressionAdapter(spec),
        run_dir=tmp_path / "command-run",
    )

    assert result["status"] == "PASS"
    assert result["measurement"]["candidate_bytes"] == len(b"TASK-123\n")
    assert result["execution"]["returncode"] == 0
