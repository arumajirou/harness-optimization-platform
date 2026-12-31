"""CPU-only unit tests for supervisor lifecycle commands (RT05).

Spec tests 4 (stale fencing/generation rejected), 6 (duplicate command
idempotent) and 14 (supervisor restart does not duplicate workers).
"""

import pytest
from test_runtime_supervisor import FakeClock, FakeSystemd, worker_unit

from optimizer_platform.contracts.runtime_contracts import LifecycleCommand
from optimizer_platform.modules.operations.model_registry import (
    ModelEntry,
    ModelRegistry,
)
from optimizer_platform.modules.operations.runtime_state import (
    RuntimeState,
    RuntimeStateStore,
)
from optimizer_platform.modules.operations.runtime_supervisor import (
    RuntimeSupervisor,
    SupervisorError,
)


def _registry() -> ModelRegistry:
    reg = ModelRegistry()
    reg.register(ModelEntry(name="qwen4", sha256="a" * 64, vram_mib=8192, startup_timeout_seconds=60.0))
    return reg


def _command(key: str = "k1", generation: int = 0, **kw) -> LifecycleCommand:
    fields = {
        "command_id": f"c-{key}",
        "idempotency_key": key,
        "expected_generation": generation,
        "actor": "operator",
        "reason": "test",
        "deadline": 30.0,
        "approval_ref": None,
    }
    fields.update(kw)
    return LifecycleCommand(**fields)


def _setup(tmp_path, lease_epoch=0):
    state_store = RuntimeStateStore(tmp_path / "state.json")
    if lease_epoch:
        state = RuntimeState(lease_token=lease_epoch, lease_epoch=lease_epoch)
        state_store.save(state)
    sup = RuntimeSupervisor(
        registry=_registry(), lease=None, state_store=state_store,
        workers=FakeSystemd(), clock=FakeClock(),
    )
    return sup


def test_duplicate_command_is_idempotent(tmp_path):
    sup = _setup(tmp_path)
    first = sup.execute_command(_command("k1", 0), "ensure", name="qwen4")
    second = sup.execute_command(_command("k1", 0), "ensure", name="qwen4")
    assert first == second
    assert sup._workers.starts.count(worker_unit("qwen4")) == 1


def test_stale_generation_rejected(tmp_path):
    sup = _setup(tmp_path, lease_epoch=5)
    with pytest.raises(SupervisorError):
        sup.execute_command(_command("k2", 4), "ensure", name="qwen4")
    assert sup._workers.starts == []


def test_matching_generation_ok(tmp_path):
    sup = _setup(tmp_path, lease_epoch=5)
    result = sup.execute_command(_command("k3", 5), "ensure", name="qwen4")
    assert result["model"] == "qwen4"


def test_actor_and_reason_recorded_in_ledger(tmp_path):
    sup = _setup(tmp_path)
    sup.execute_command(_command("k4", 0, actor="alice", reason="maintenance"), "ensure", name="qwen4")
    entry = sup.status()["command_ledger"]["k4"]
    assert entry["actor"] == "alice"
    assert entry["reason"] == "maintenance"
    assert entry["command_id"] == "c-k4"


def test_supervisor_restart_no_duplicate_worker(tmp_path):
    """Test 14: a fresh supervisor over the same state file reuses the ledger."""
    state_store = RuntimeStateStore(tmp_path / "state.json")
    workers = FakeSystemd()
    sup1 = RuntimeSupervisor(
        registry=_registry(), lease=None, state_store=state_store,
        workers=workers, clock=FakeClock(),
    )
    sup1.execute_command(_command("k5", 0), "ensure", name="qwen4")
    # "restart": same state store, same fake systemd, new supervisor object
    sup2 = RuntimeSupervisor(
        registry=_registry(), lease=None, state_store=state_store,
        workers=workers, clock=FakeClock(),
    )
    result = sup2.execute_command(_command("k5", 0), "ensure", name="qwen4")
    assert result == {"model": "qwen4", "status": "ready"} or result["model"] == "qwen4"
    assert workers.starts.count(worker_unit("qwen4")) == 1
