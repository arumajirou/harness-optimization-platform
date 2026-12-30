import json
import sys

from optimizer_platform.integrations.context_compression.audit import (
    CommandCompressionAdapter,
    run_candidate_audit,
)
from optimizer_platform.integrations.context_compression.fake import FAKE_BASELINE
from optimizer_platform.integrations.context_compression.registry import (
    candidate_specs,
    local_executable_specs,
)
from optimizer_platform.interfaces.cli import context_compression_audit as cli


def test_rtk_log_is_a_local_executable_stdin_filter_and_default_catalog_stays_disabled():
    specs = {spec.name: spec for spec in local_executable_specs()}

    assert set(specs) == {"rtk-log"}
    rtk_log = specs["rtk-log"]
    assert rtk_log.command == ("rtk", "log")
    assert rtk_log.executable is True
    assert rtk_log.requires_network is False
    assert rtk_log.requires_secrets is False
    assert rtk_log.commit == "bfdbcec4153fbd69da7845c66802ebdac757c631"
    assert all(not spec.executable for spec in candidate_specs())


def test_rtk_log_contract_measures_stdin_stdout_when_binary_is_on_path(
    tmp_path, monkeypatch
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_rtk = bin_dir / "rtk"
    fake_rtk.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "lines = sys.stdin.buffer.read().splitlines(keepends=True)\n"
        "sys.stdout.buffer.write(b''.join(lines[:4]))\n",
        encoding="utf-8",
    )
    fake_rtk.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))

    spec = local_executable_specs()[0]
    result = run_candidate_audit(
        spec=spec,
        baseline=FAKE_BASELINE,
        adapter=CommandCompressionAdapter(spec),
        run_dir=tmp_path / "run",
    )

    assert result["status"] == "PASS"
    assert result["measurement"]["reduction_percent"] > 0
    assert result["execution"]["returncode"] == 0


def test_catalog_execute_marks_rtk_log_inconclusive_when_binary_is_missing(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    output = tmp_path / "report.json"

    code = cli.main(
        [
            "--run-id",
            "rtk-missing",
            "--output",
            str(output),
            "--mode",
            "catalog",
            "--execute",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    entry = next(
        c for c in payload["candidates"] if c["candidate"]["name"] == "rtk-log"
    )
    assert entry["status"] == "INCONCLUSIVE"
    assert entry["reason"] == "command not found on PATH"
    assert entry["run_count"] == 0
    assert code == 1


def test_catalog_without_execute_lists_rtk_log_as_not_run(tmp_path, capsys):
    output = tmp_path / "report.json"

    cli.main(["--run-id", "rtk-plan", "--output", str(output), "--mode", "catalog"])
    payload = json.loads(capsys.readouterr().out)

    entry = next(
        c for c in payload["candidates"] if c["candidate"]["name"] == "rtk-log"
    )
    assert entry["status"] == "NOT_RUN"
    assert entry["reason"] == "execution requires the explicit --execute flag"
    assert entry["run_count"] == 0
