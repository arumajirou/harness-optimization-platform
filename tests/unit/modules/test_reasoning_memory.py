"""Experience memory for routing decisions: record, recall, no secrets, no auto-promote."""

from optimizer_platform.modules.reasoning.memory import RoutingMemory, RoutingRecord


def test_record_and_recall(tmp_path):
    mem = RoutingMemory(db_path=tmp_path / "routing.sqlite3")
    rec = RoutingRecord(
        task_category="PYTHON",
        method="PYTHON",
        initial_budget=1024,
        final_budget=2048,
        tokens_used=5000,
        tool_calls=3,
        tool_failures=1,
        seconds=12.5,
        verified=True,
        model_revision="swift-qwen4",
        engine_config="auto",
    )
    mem.record(rec)
    got = mem.recall("PYTHON")
    assert got is not None
    assert got.method == "PYTHON"
    assert got.verified is True


def test_recall_unknown_category_returns_none(tmp_path):
    mem = RoutingMemory(db_path=tmp_path / "routing.sqlite3")
    assert mem.recall("SHELL") is None


def test_secrets_are_stripped(tmp_path):
    mem = RoutingMemory(db_path=tmp_path / "routing.sqlite3")
    rec = RoutingRecord(
        task_category="PYTHON",
        method="PYTHON",
        initial_budget=1024,
        final_budget=1024,
        tokens_used=100,
        tool_calls=1,
        tool_failures=0,
        seconds=1.0,
        verified=True,
        model_revision="x",
        engine_config="token=sk-secret123",
    )
    mem.record(rec)
    got = mem.recall("PYTHON")
    assert "sk-secret123" not in got.engine_config
    assert "token=" not in got.engine_config


def test_unverified_policy_not_promoted(tmp_path):
    mem = RoutingMemory(db_path=tmp_path / "routing.sqlite3")
    rec = RoutingRecord(
        task_category="PYTHON",
        method="PYTHON",
        initial_budget=1024,
        final_budget=1024,
        tokens_used=100,
        tool_calls=1,
        tool_failures=0,
        seconds=1.0,
        verified=False,
        model_revision="x",
        engine_config="auto",
    )
    mem.record(rec)
    # An unverified record must not be treated as a promotable policy.
    assert mem.promotable("PYTHON") is None


def test_verified_record_is_promotable(tmp_path):
    mem = RoutingMemory(db_path=tmp_path / "routing.sqlite3")
    rec = RoutingRecord(
        task_category="PYTHON",
        method="PYTHON",
        initial_budget=1024,
        final_budget=1024,
        tokens_used=100,
        tool_calls=1,
        tool_failures=0,
        seconds=1.0,
        verified=True,
        model_revision="x",
        engine_config="auto",
    )
    mem.record(rec)
    assert mem.promotable("PYTHON") is not None


def test_setgid_parent_inheritance_keeps_storage_private(tmp_path):
    """Regression: directories created under a setgid parent inherit the group
    and the setgid bit; permission bits must stay private (no group/other leak)
    and the database file must be owner-only, like the context_guard storage."""
    import os
    import stat

    from optimizer_platform.modules.reasoning.memory import RoutingMemory

    parent = tmp_path / "state"
    parent.mkdir()
    os.chmod(parent, 0o3700)  # setgid + 0o700
    db_path = parent / "db" / "routing.sqlite"
    RoutingMemory(db_path=db_path)
    child = parent / "db"
    assert child.stat().st_mode & stat.S_ISGID  # setgid bit inherited
    assert (
        child.stat().st_mode & 0o777 == 0o700
    )  # no permission leak (setgid may be inherited)
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600  # owner-only database
