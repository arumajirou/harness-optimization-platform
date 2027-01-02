"""End-to-end CLI flow against a temporary SQLite database."""

import json

from optimizer_platform.contracts.candidate import canonical_hash
from optimizer_platform.interfaces.cli.main import main


def _run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr().out
    return code, json.loads(out) if out.strip() else {}


def test_cli_full_flow(tmp_path, capsys):
    db = ["--db", str(tmp_path / "cli.sqlite")]
    baseline_hash = canonical_hash({"model_ref": "baseline", "prompt_ref": "p1"})
    candidate_hash = canonical_hash({"model_ref": "candidate", "prompt_ref": "p1"})

    code, _ = _run(
        capsys,
        *db,
        "experiment",
        "create",
        "--id",
        "e1",
        "--budget",
        "10000000",
        "--floor",
        "0.8",
        "--baseline-quality",
        "0.9",
        "--candidate-quality",
        "0.92",
    )
    assert code == 0

    code, dep = _run(
        capsys,
        *db,
        "deployment",
        "promote",
        "--hash",
        baseline_hash,
        "--evaluated",
        baseline_hash,
    )
    assert code == 0 and dep["generation"] == 1

    code, payload = _run(capsys, *db, "experiment", "run", "--id", "e1")
    assert code == 0
    assert payload["gate"] == "PASS"
    assert payload["resumed"] is False

    # Restart: same DB, run again -> resumed, no duplicate trial, no double charge.
    code, payload = _run(capsys, *db, "experiment", "run", "--id", "e1")
    assert code == 0
    assert payload["resumed"] is True

    code, status = _run(capsys, *db, "experiment", "status", "--id", "e1")
    assert code == 0
    assert len(status["trials"]) == 1
    assert status["budget"]["settled_total"] == 500_000
    assert status["budget"]["open_total"] == 0

    # The experiment promoted the exact evaluated candidate; rollback restores baseline.
    code, dep = _run(capsys, *db, "deployment", "status")
    assert code == 0 and dep["active"] == candidate_hash and dep["generation"] == 2
    code, dep = _run(capsys, *db, "deployment", "rollback")
    assert code == 0 and dep["active"] == baseline_hash and dep["generation"] == 3

    code, st = _run(capsys, *db, "deployment", "status")
    assert code == 0
    assert [h["action"] for h in st["history"]] == ["promote", "promote", "rollback"]

    # Evaluation comparison and candidate inspection.
    code, cmp = _run(capsys, *db, "evaluation", "compare", "--id", "e1")
    assert code == 0 and cmp["gate"] == "PASS"

    code, _cand = _run(capsys, *db, "candidate", "show", "--hash", "nope")
    assert code == 1


def test_cli_rejects_regression_and_unknown_cost(capsys):
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as td:
        db = ["--db", str(Path(td) / "reject.sqlite")]

        # Quality regression -> FAIL, exit 1.
        _run(
            capsys,
            *db,
            "experiment",
            "create",
            "--id",
            "r1",
            "--budget",
            "10000000",
            "--floor",
            "0.8",
            "--baseline-quality",
            "0.9",
            "--candidate-quality",
            "0.5",
        )
        code, payload = _run(capsys, *db, "experiment", "run", "--id", "r1")
        assert code == 1
        assert payload["gate"] == "FAIL"
        assert "quality_regression" in payload["reasons"]

        # Unknown cost -> INCONCLUSIVE, exit 1 (cannot promote).
        _run(
            capsys,
            *db,
            "experiment",
            "create",
            "--id",
            "u1",
            "--budget",
            "10000000",
            "--floor",
            "0.8",
            "--baseline-quality",
            "0.9",
            "--candidate-quality",
            "0.95",
            "--cost-unknown",
        )
        code, payload = _run(capsys, *db, "experiment", "run", "--id", "u1")
        assert code == 1
        assert payload["gate"] == "INCONCLUSIVE"
        assert "unknown_cost" in payload["reasons"]
