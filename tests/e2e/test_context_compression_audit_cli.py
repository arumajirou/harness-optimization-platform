import json

from optimizer_platform.interfaces.cli.context_compression_audit import main


def test_fake_context_audit_cli_writes_json_and_markdown(tmp_path, capsys):
    output = tmp_path / "report.json"

    code = main([
        "--run-id", "fake-e2e",
        "--output", str(output),
        "--mode", "fake",
    ])
    payload = json.loads(capsys.readouterr().out)

    assert code == 0
    assert payload["run_id"] == "fake-e2e"
    assert payload["summary"]["PASS"] == 1
    assert payload["candidates"][0]["status"] == "PASS"
    assert payload["candidates"][0]["retrieval"]["status"] == "PASS"
    assert payload["candidates"][0]["run_count"] == 1
    assert payload["candidates"][0]["duration_range_seconds"] == [0.0, 0.0]
    assert payload["performance_claim"] is False
    assert output.exists()
    markdown = output.with_suffix(".md")
    assert markdown.exists()
    assert "noise-line" not in output.read_text()
    assert "noise-line" not in markdown.read_text()
    assert (tmp_path / "work" / "fake" / "raw" / "stdout-1.bin").exists()
