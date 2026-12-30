import json
import sys

from optimizer_platform.interfaces.cli.main import main


def test_benchmark_list_does_not_create_platform_db(tmp_path, capsys):
    db = tmp_path / "do-not-create.sqlite"
    assert main(["--db", str(db), "benchmark", "list"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 12
    assert not db.exists()


def test_real_local_surface_run_persists_verdict_and_resumes(tmp_path, capsys):
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "suite": "harness-surfaces",
                "run_id": "surface-test",
                "revision": "887e9fe",
                "model": "none-local-executor",
                "task_ids": [
                    "H01",
                    "H02",
                    "H03",
                    "H04",
                    "H05",
                    "H06",
                    "H07",
                    "H08",
                    "H09",
                    "H10",
                    "H11",
                    "H12",
                    "H13",
                    "H14",
                    "H15",
                    "H16",
                ],
                "output_dir": str(tmp_path),
                "native_python": sys.executable,
            }
        )
    )
    assert main(["benchmark", "run", "--config", str(config)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["completed"] == 16
    assert result["status"] == "COMPLETED"
    process = tmp_path / "surface-test/process-state.json"
    first = process.read_bytes()
    assert main(["benchmark", "run", "--config", str(config)]) == 0
    capsys.readouterr()
    assert process.read_bytes() == first


def test_imported_incomplete_score_has_nonzero_exit(tmp_path, capsys):
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps(
            {
                "suite": "longbench",
                "run_id": "import",
                "revision": "a" * 40,
                "model": "swift",
                "task_ids": ["a", "b"],
                "output_dir": str(tmp_path),
            }
        )
    )
    native = tmp_path / "native.json"
    native.write_text(json.dumps([{"_id": "a", "judge": True}]))
    assert (
        main(
            [
                "benchmark",
                "import-results",
                "--config",
                str(config),
                "--results",
                str(native),
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().out)["status"] == "INCONCLUSIVE"


def test_plan_does_not_create_output_directory(tmp_path, capsys):
    root = tmp_path / "untouched"
    config = tmp_path / "plan.json"
    config.write_text(
        json.dumps(
            {
                "suite": "harness-surfaces",
                "run_id": "plan",
                "revision": "a" * 40,
                "model": "none",
                "task_ids": ["H01"],
                "output_dir": str(root),
            }
        )
    )
    assert main(["benchmark", "plan", "--config", str(config)]) == 0
    assert json.loads(capsys.readouterr().out)["steps"]
    assert not root.exists()
