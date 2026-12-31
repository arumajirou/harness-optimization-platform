"""CPU-only unit tests for the runtime state machine per Issue #60 spec v1.0 §2.

The state machine evolved from the 6-state prototype (task T3) to the spec
machine; these tests extend, not weaken, the original invariants (atomic
save, persistence, transition validation).
"""

import pytest

from optimizer_platform.modules.operations.runtime_state import (
    VALID_TRANSITIONS,
    DomainEvent,
    EventJournal,
    InvalidTransition,
    LifecycleState,
    RuntimeState,
    RuntimeStateStore,
    WorkerIdentity,
)


def _store(tmp_path) -> RuntimeStateStore:
    return RuntimeStateStore(tmp_path / "runtime-state.json")


def test_spec_valid_path(tmp_path):
    store = _store(tmp_path)
    state = store.load()
    assert state.phase == LifecycleState.STOPPED
    for to in (
        LifecycleState.LEASE_PENDING, LifecycleState.STARTING, LifecycleState.LOADING,
        LifecycleState.WARMING, LifecycleState.READY, LifecycleState.BUSY,
        LifecycleState.READY, LifecycleState.DRAINING, LifecycleState.STOPPING,
        LifecycleState.VERIFYING_RELEASE, LifecycleState.STOPPED,
    ):
        state = store.transition(state, to)
    assert state.phase == LifecycleState.STOPPED


def test_abnormal_path_to_quarantine_and_recovery(tmp_path):
    store = _store(tmp_path)
    state = store.load()
    for to in (LifecycleState.LEASE_PENDING, LifecycleState.STARTING, LifecycleState.LOADING,
               LifecycleState.WARMING, LifecycleState.FAILED, LifecycleState.QUARANTINED,
               LifecycleState.RECOVERING, LifecycleState.STOPPED):
        state = store.transition(state, to)
    assert state.phase == LifecycleState.STOPPED


def test_invalid_transitions_rejected(tmp_path):
    store = _store(tmp_path)
    state = store.load()
    for to in (LifecycleState.READY, LifecycleState.LOADING, LifecycleState.QUARANTINED):
        with pytest.raises(InvalidTransition):
            store.transition(state, to)
    assert store.load().phase == LifecycleState.STOPPED
    # quarantine never goes straight to ready
    q = RuntimeState(phase=LifecycleState.QUARANTINED)
    with pytest.raises(InvalidTransition):
        store.transition(q, LifecycleState.READY)


def test_transition_table_matches_spec():
    S = LifecycleState
    assert VALID_TRANSITIONS[S.STOPPED] == frozenset({S.LEASE_PENDING})
    assert VALID_TRANSITIONS[S.LEASE_PENDING] == frozenset({S.STARTING, S.FAILED})
    assert VALID_TRANSITIONS[S.STARTING] == frozenset({S.LOADING, S.FAILED})
    assert VALID_TRANSITIONS[S.LOADING] == frozenset({S.WARMING, S.FAILED})
    assert VALID_TRANSITIONS[S.WARMING] == frozenset({S.READY, S.FAILED})
    assert VALID_TRANSITIONS[S.READY] == frozenset({S.BUSY, S.DRAINING, S.FAILED})
    assert VALID_TRANSITIONS[S.BUSY] == frozenset({S.READY, S.DRAINING, S.FAILED})
    assert VALID_TRANSITIONS[S.DRAINING] == frozenset({S.STOPPING, S.FAILED})
    assert VALID_TRANSITIONS[S.STOPPING] == frozenset({S.VERIFYING_RELEASE, S.FAILED})
    assert VALID_TRANSITIONS[S.VERIFYING_RELEASE] == frozenset({S.STOPPED, S.FAILED})
    assert VALID_TRANSITIONS[S.FAILED] == frozenset({S.QUARANTINED, S.RECOVERING})
    assert VALID_TRANSITIONS[S.QUARANTINED] == frozenset({S.RECOVERING})
    assert VALID_TRANSITIONS[S.RECOVERING] == frozenset({S.STOPPED, S.QUARANTINED})


def test_save_is_atomic_and_reloadable(tmp_path):
    store = _store(tmp_path)
    state = RuntimeState(
        resident_model="qwen4",
        phase=LifecycleState.READY,
        lease_token=3,
        lease_epoch=3,
        restart_counts={"qwen4": 1},
        last_error=None,
    )
    store.save(state)
    assert _store(tmp_path).load() == state


def test_restart_counts_persist(tmp_path):
    store = _store(tmp_path)
    state = store.load()
    state.restart_counts["qwen4"] = 2
    store.save(state)
    assert _store(tmp_path).load().restart_counts == {"qwen4": 2}


def test_transition_persists_immediately(tmp_path):
    store = _store(tmp_path)
    state = store.transition(store.load(), LifecycleState.LEASE_PENDING)
    assert _store(tmp_path).load().phase == LifecycleState.LEASE_PENDING


# -- WorkerIdentity: PID reuse safety (spec test 11) --


def _identity(**kw) -> WorkerIdentity:
    fields = {
        "unit_name": "model-worker@qwen4.service",
        "pid": 4242,
        "process_start_ticks": 100,
        "boot_id": "boot-a",
        "cgroup": "/sys/fs/cgroup/system.slice/model-worker@qwen4.service",
        "endpoint": "http://127.0.0.1:8080",
        "config_hash": "a" * 64,
    }
    fields.update(kw)
    return WorkerIdentity(**fields)


def test_identity_matches_same_observation():
    assert _identity().matches(_identity()) is True


def test_pid_reuse_detected():
    same_pid_new_start = _identity(process_start_ticks=999)
    assert _identity().matches(same_pid_new_start) is False


def test_boot_id_change_detected():
    assert _identity().matches(_identity(boot_id="boot-b")) is False


def test_identity_requires_all_fields():
    with pytest.raises(ValueError):
        _identity(pid=0)
    with pytest.raises(ValueError):
        _identity(boot_id="")


# -- Domain events with correlation/causation ids (spec §1) --


def test_event_journal_assigns_ids():
    journal = EventJournal()
    ev = journal.append("WorkerSpawned", model_id="qwen4", worker_pid=4242)
    assert isinstance(ev, DomainEvent)
    assert ev.kind == "WorkerSpawned"
    assert ev.event_id and ev.correlation_id
    assert ev.causation_id is None
    follow = journal.append("ModelReady", correlation_id=ev.correlation_id, causation_id=ev.event_id)
    assert follow.causation_id == ev.event_id
    assert [e.kind for e in journal.events()] == ["WorkerSpawned", "ModelReady"]
