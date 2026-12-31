"""J-02 regression: recovery must verify process identity before adopting.

Judge repro (judge-repros.py j02) showed recover() ignoring the identity
fields of proc observations: a contradictory observation (pid 999999 /
start_ticks -1) left the phase at `ready` (IDENTITY_IGNORED=YES) although
runtime_ownership.verify_ownership existed but was never wired.

Required: reject invalid PID, invalid process start time, mismatched boot id,
mismatched cgroup, mismatched model fingerprint, stale lease generation and
unknown ownership — every rejection enters QUARANTINED (never READY).
CPU-only, deterministic fakes.
"""

import pytest
from test_runtime_supervisor import FakeClock, FakeSystemd

from optimizer_platform.modules.operations.model_registry import (
    ModelEntry,
    ModelRegistry,
)
from optimizer_platform.modules.operations.runtime_state import (
    LifecycleState,
    RuntimeStateStore,
    WorkerIdentity,
)
from optimizer_platform.modules.operations.runtime_supervisor import (
    RuntimeSupervisor,
    worker_unit,
)

CG = "/sys/fs/cgroup/system.slice/model-worker@qwen4.service"


def _identity(**overrides):
    fields = {
        "unit_name": worker_unit("qwen4"),
        "pid": 4242,
        "process_start_ticks": 100,
        "boot_id": "boot-a",
        "cgroup": CG,
        "endpoint": "http://127.0.0.1:8080",
        "config_hash": "a" * 64,
    }
    fields.update(overrides)
    return WorkerIdentity(**fields)


def _obs(**overrides):
    fields = {
        "pid": 4242,
        "start_ticks": 100,
        "boot_id": "boot-a",
        "cgroup": CG,
        "cmd_fingerprint": "a" * 64,
    }
    fields.update(overrides)
    return fields


def _supervisor(tmp_path, *, workers=None):
    reg = ModelRegistry()
    reg.register(ModelEntry(name="qwen4", sha256="a" * 64, vram_mib=8192, startup_timeout_seconds=60.0))
    sup = RuntimeSupervisor(
        registry=reg,
        lease=None,
        state_store=RuntimeStateStore(tmp_path / "state.json"),
        workers=workers or FakeSystemd(),
        clock=FakeClock(),
    )
    sup.ensure_model("qwen4")
    return sup


def test_judge_contradictory_observation_quarantined(tmp_path):
    """The exact judge repro shape: invalid pid/start_ticks observation."""
    sup = _supervisor(tmp_path)
    result = sup.recover(proc_table=lambda u: {"pid": 999999, "start_ticks": -1})
    assert result["quarantined"] == [worker_unit("qwen4")]
    assert sup.status()["phase"] == LifecycleState.QUARANTINED.value


def test_invalid_pid_rejected(tmp_path):
    sup = _supervisor(tmp_path)
    result = sup.recover(proc_table=lambda u: {"pid": 0, "start_ticks": 100})
    assert result["quarantined"] == [worker_unit("qwen4")]
    assert "pid" in (sup.status()["last_error"] or "")


def test_invalid_start_time_rejected(tmp_path):
    sup = _supervisor(tmp_path)
    result = sup.recover(proc_table=lambda u: {"pid": 4242, "start_ticks": -5})
    assert result["quarantined"] == [worker_unit("qwen4")]
    assert "start" in (sup.status()["last_error"] or "").lower()


def test_boot_id_mismatch_quarantined(tmp_path):
    sup = _supervisor(tmp_path)
    sup.record_worker_identity("qwen4", _identity())
    result = sup.recover(proc_table=lambda u: _obs(boot_id="boot-b"))
    assert result["quarantined"] == [worker_unit("qwen4")]
    assert "boot_id" in (sup.status()["last_error"] or "")


def test_cgroup_mismatch_quarantined(tmp_path):
    sup = _supervisor(tmp_path)
    sup.record_worker_identity("qwen4", _identity())
    result = sup.recover(proc_table=lambda u: _obs(cgroup="/sys/fs/cgroup/system.slice/other.service"))
    assert result["quarantined"] == [worker_unit("qwen4")]
    assert "cgroup" in (sup.status()["last_error"] or "")


def test_model_fingerprint_mismatch_quarantined(tmp_path):
    sup = _supervisor(tmp_path)
    sup.record_worker_identity("qwen4", _identity())
    result = sup.recover(proc_table=lambda u: _obs(cmd_fingerprint="b" * 64))
    assert result["quarantined"] == [worker_unit("qwen4")]
    assert "fingerprint" in (sup.status()["last_error"] or "").lower()


def test_pid_reuse_quarantined(tmp_path):
    """Same PID, different start ticks => a different worker (spec test 11)."""
    sup = _supervisor(tmp_path)
    sup.record_worker_identity("qwen4", _identity())
    result = sup.recover(proc_table=lambda u: _obs(start_ticks=999))
    assert result["quarantined"] == [worker_unit("qwen4")]
    assert "pid_reuse" in (sup.status()["last_error"] or "")


def test_matching_identity_adopts_worker(tmp_path):
    """Verified identity does not quarantine; phase stays READY."""
    sup = _supervisor(tmp_path)
    sup.record_worker_identity("qwen4", _identity())
    result = sup.recover(proc_table=lambda u: _obs())
    assert result["quarantined"] == []
    assert sup.status()["phase"] == LifecycleState.READY.value


def test_unrecorded_identity_never_adopts(tmp_path):
    """Fail closed: an observation without a recorded desired identity is
    unknown ownership and must never leave the worker READY."""
    sup = _supervisor(tmp_path)
    result = sup.recover(proc_table=lambda u: _obs())
    assert result["quarantined"] == [worker_unit("qwen4")]
    assert sup.status()["phase"] == LifecycleState.QUARANTINED.value


def test_record_identity_requires_resident_model(tmp_path):
    from optimizer_platform.modules.operations.runtime_supervisor import SupervisorError

    sup = _supervisor(tmp_path)
    sup.stop_model("qwen4")
    with pytest.raises(SupervisorError):
        sup.record_worker_identity("qwen4", _identity())


def test_identity_persists_across_state_reload(tmp_path):
    """Backward compatibility: state JSON without worker_identity loads as None."""
    import json

    sup = _supervisor(tmp_path)
    sup.record_worker_identity("qwen4", _identity())
    store = RuntimeStateStore(tmp_path / "state.json")
    raw = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert raw["worker_identity"]["pid"] == 4242
    legacy = dict(raw)
    legacy.pop("worker_identity")
    (tmp_path / "state.json").write_text(json.dumps(legacy), encoding="utf-8")
    assert store.load().worker_identity is None