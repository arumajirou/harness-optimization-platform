import json

from optimizer_platform.interfaces.cli.main import main


def test_fake_demo_covers_optimizer_choice_recovery_and_rollback(tmp_path, capsys):
    db = tmp_path / "demo.sqlite"
    code = main(["--db", str(db), "fake-demo"])
    payload = json.loads(capsys.readouterr().out)
    assert code == 0
    assert payload["optimizer_a"]["gate"] == "PASS"
    assert payload["optimizer_b"]["gate"] == "PASS"
    assert payload["rejected"]["gate"] == "FAIL"
    assert payload["hold"]["gate"] == "INCONCLUSIVE"
    assert payload["restart"]["resumed"] is True
    assert payload["restart"]["trial_count"] == 1
    assert payload["rollback"]["active"] is not None
