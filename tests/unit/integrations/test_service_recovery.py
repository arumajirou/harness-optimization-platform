"""Discovery, planned stop and exact restoration, against a simulated host."""

import dataclasses
import json

import pytest

from optimizer_platform.integrations.benchmarks import service_recovery as sr
from optimizer_platform.integrations.benchmarks.host_probe import (
    ProcessIdentity,
    RouterCapabilities,
)
from recovery_fakes import LEASES, FakeHost


@pytest.fixture
def host():
    h = FakeHost()
    h.load("orig-512k")
    return h


def codes(report):
    return {f.code for f in report.failures}


def original(host):
    found = sr.discover(host)
    assert found.service is not None, found.failures
    return found.service


STOP = sr.StopPolicy(quiet_seconds=10, timeout_seconds=60, poll_seconds=2)
RESTORE = sr.RestorePolicy(
    budget_seconds=300,
    load_timeout_seconds=100,
    poll_seconds=5,
    confirmations=2,
    settle_seconds=5,
    max_triggers=3,
)


# ------------------------------------------------ 1. discovery and ownership


def test_discovery_records_full_identity_context_leases_and_gpu(host):
    svc = original(host)
    assert (svc.model, svc.port, svc.context, svc.engine_model) == (
        "orig-512k",
        19216,
        524288,
        "Orig",
    )
    assert svc.leader.ppid == svc.router.pid == 500
    assert {p.pid for p in svc.tree} == {svc.leader.pid, svc.leader.pid + 1}
    assert svc.gpu_pids == (svc.leader.pid + 1,)
    assert sr.ServiceObservation.from_dict(json.loads(json.dumps(svc.to_dict()))) == svc


def test_router_outage_is_not_reported_as_no_model(host):
    host.router_error = "connection refused"
    assert codes(sr.discover(host)) == {"ROUTER_UNREACHABLE"}
    host.router_error = None
    host.evict()
    assert codes(sr.discover(host)) == {"NO_MODEL_SERVED"}


def test_process_outside_the_router_tree_is_refused(host):
    pid = host.serving["pid"]
    host.procs[pid] = dataclasses.replace(host.procs[pid], ppid=1)
    assert "NOT_ROUTER_CHILD" in codes(sr.discover(host))


def test_foreign_cgroup_is_refused(host):
    pid = host.serving["pid"]
    host.procs[pid] = dataclasses.replace(host.procs[pid], cgroup="/user.slice/x.scope")
    assert "CGROUP_MISMATCH" in codes(sr.discover(host))


# ------------------------------------------------ 2/3/4. planned stop


def test_stop_reports_model_changed_when_original_was_evicted_during_grace(host):
    """Root cause A: the 2026-12-30 failure was silent 'no service stopped'."""
    svc = original(host)
    host.load("other-512k")
    report = sr.stop_service(svc, host, STOP)
    assert (report.stopped, report.acted) == (False, False)
    assert codes(report) == {"MODEL_CHANGED"}
    detail = report.reason
    assert "orig-512k" in detail and "other-512k" in detail
    assert host.unloads == [] and host.signals == []


def test_stop_accepts_a_reloaded_original_with_a_new_pid(host):
    svc = original(host)
    host.load("orig-512k")
    report = sr.stop_service(svc, host, STOP)
    assert report.stopped, report.failures
    assert report.target.leader.pid != svc.leader.pid


def test_stop_refuses_pid_reuse_between_validation_and_action(host):
    svc = original(host)

    def reuse(_service):
        pid = host.serving["pid"]
        host.procs[pid] = dataclasses.replace(host.procs[pid], starttime=999999)

    report = sr.stop_service(svc, host, STOP, on_intent=reuse)
    assert codes(report) == {"IDENTITY_CHANGED"} and not report.acted
    assert host.signals == [] and host.unloads == []


@pytest.mark.parametrize(
    "mutate, code",
    [
        (lambda h: h.activity.update(state="generating"), "ACTIVE_REQUESTS"),
        (lambda h: h.at(4, lambda: h.activity.update(requests=3)), "ACTIVE_REQUESTS"),
        (lambda h: setattr(h, "metrics_error", "timeout"), "METRICS_UNAVAILABLE"),
        (lambda h: setattr(h, "gpu", None), "GPU_UNKNOWN"),
        (lambda h: h.gpu.append((7777, 10)), "FOREIGN_GPU_PROCESS"),
        (lambda h: h.lease_holders.update({LEASES[1]: (7777,)}), "LEASE_NOT_OWNED"),
        (lambda h: h.lease_holders.update({LEASES[0]: ()}), "LEASE_NOT_OWNED"),
        (lambda h: h.models["orig-512k"].update(context=131072), "CONTEXT_MISMATCH"),
        (lambda h: h.serving.update(state="starting"), "NOT_READY"),
    ],
)
def test_stop_refusals_each_have_a_distinct_code_and_do_nothing(host, mutate, code):
    svc = original(host)
    mutate(host)
    report = sr.stop_service(svc, host, STOP)
    assert code in codes(report)
    assert not report.acted and not report.stopped and report.reason
    assert host.signals == [] and host.unloads == []


def test_stop_records_intent_before_acting_and_waits_for_leases_and_gpu(host):
    svc = original(host)
    order = []
    real = host.router_unload
    host.router_unload = lambda m, timeout: (order.append("act"), real(m, timeout))
    report = sr.stop_service(
        svc, host, STOP, on_intent=lambda s: order.append("intent")
    )
    assert report.stopped and report.method == "router_unload"
    assert order == ["intent", "act"]
    assert host.gpu == [] and all(not h for h in host.lease_holders.values())


def test_stop_uses_verified_signal_when_the_unload_endpoint_is_absent(host):
    host.capabilities = RouterCapabilities("v100", True, False, ("unload unverified",))
    svc = original(host)
    report = sr.stop_service(svc, host, STOP)
    assert report.stopped and report.method == "verified_sigterm"
    assert host.signals == [(svc.leader.pid, 15)] and host.unloads == []


def test_stop_is_bounded_and_names_the_survivors(host):
    svc = original(host)
    host.ignore_stop = True
    report = sr.stop_service(svc, host, STOP)
    assert report.acted and not report.stopped  # restoration is now required
    assert "STOP_TIMEOUT" in codes(report) and str(svc.leader.pid) in report.reason
    assert host.now <= STOP.quiet_seconds + STOP.timeout_seconds + STOP.poll_seconds


def test_stop_fails_when_another_client_takes_the_gpu_immediately(host):
    svc = original(host)
    real = host.router_unload
    host.router_unload = lambda m, timeout: (real(m, timeout), host.load("other-512k"))
    report = sr.stop_service(svc, host, STOP)
    assert report.acted and not report.stopped
    assert "GPU_RETAKEN" in codes(report)


# ------------------------------------------------ 5/7/9. restoration


def test_restore_reloads_and_verifies_the_exact_original(host):
    svc = original(host)
    host.evict()
    report = sr.restore_service(svc, host, RESTORE)
    assert report.restored, report.failures
    assert host.chats == ["orig-512k"]
    assert report.failures == () and report.service.context == svc.context


def test_restore_never_evicts_a_model_another_client_is_using(host):
    """Root cause B: restoration displaced a model in use and then lost the race."""
    svc = original(host)
    host.load("other-512k")
    report = sr.restore_service(svc, host, RESTORE)
    assert not report.restored and "OTHER_MODEL_IN_USE" in codes(report)
    assert host.chats == [] and host.serving["model"] == "other-512k"
    assert host.now <= RESTORE.budget_seconds + RESTORE.poll_seconds


def test_http_reply_alone_is_not_restoration_when_the_model_is_swapped_away(host):
    svc = original(host)
    host.evict()
    real = host.chat

    def chat_then_swap(model, timeout):
        reply = real(model, timeout)
        host.load("other-512k")
        return reply

    host.chat = chat_then_swap
    report = sr.restore_service(svc, host, RESTORE)
    assert not report.restored and "OTHER_MODEL_IN_USE" in codes(report)
    assert report.reason


def test_restore_requires_stability_across_confirmations(host):
    svc = original(host)
    host.evict()
    host.at(RESTORE.settle_seconds, lambda: host.load("other-512k"))
    assert not sr.restore_service(svc, host, RESTORE).restored


@pytest.mark.parametrize(
    "mutate, code",
    [
        (lambda h: h.models["orig-512k"].update(context=131072), "CONTEXT_MISMATCH"),
        (
            lambda h: h.models["orig-512k"].update(engine_model="Imposter"),
            "ENGINE_MODEL_MISMATCH",
        ),
        (lambda h: setattr(h, "metrics_error", "boom"), "METRICS_UNAVAILABLE"),
        (lambda h: setattr(h, "chat_error", "HTTP 500"), "INFERENCE_FAILED"),
        (lambda h: setattr(h, "reply", "banana"), "INFERENCE_FAILED"),
        (lambda h: setattr(h, "config_hash", lambda p: "changed"), "CONFIG_DRIFT"),
    ],
)
def test_restore_failure_always_names_its_cause(host, mutate, code):
    svc = original(host)
    host.evict()
    mutate(host)
    report = sr.restore_service(svc, host, RESTORE, config_hashes={"/router.yaml": "h"})
    assert not report.restored
    assert code in codes(report) and report.reason


@pytest.mark.parametrize(
    "break_it, code",
    [
        (lambda h: h.lease_holders.update({LEASES[0]: (4242,)}), "LEASE_NOT_OWNED"),
        (lambda h: setattr(h, "gpu", []), "GPU_NOT_OWNED"),
        (lambda h: h.gpu.append((4242, 1)), "FOREIGN_GPU_PROCESS"),
        (
            lambda h: h.procs.update(
                {
                    h.serving["pid"]: ProcessIdentity(
                        h.serving["pid"], 1, 9, "/other", "/bin/evil"
                    )
                }
            ),
            "NOT_ROUTER_CHILD",
        ),
    ],
)
def test_restore_checks_process_lease_and_gpu_ownership(host, break_it, code):
    svc = original(host)
    host.evict()
    real = host.load

    def load(model):
        real(model)
        break_it(host)

    host.load = load
    report = sr.restore_service(svc, host, RESTORE)
    assert not report.restored and code in codes(report)


def test_restore_waits_for_a_held_lease_without_triggering_a_load(host):
    svc = original(host)
    host.evict()
    host.lease_holders[LEASES[0]] = (7777,)
    host.at(40, lambda: host.lease_holders.update({LEASES[0]: ()}))
    report = sr.restore_service(svc, host, RESTORE)
    assert report.restored and host.now >= 40


def test_restore_trigger_count_and_time_are_bounded(host):
    svc = original(host)
    host.evict()
    host.chat_error = "HTTP 503"
    report = sr.restore_service(svc, host, RESTORE)
    assert len(host.chats) == RESTORE.max_triggers
    assert host.now <= RESTORE.budget_seconds + RESTORE.poll_seconds
    assert "INFERENCE_FAILED" in codes(report)


def test_restore_without_a_recorded_original_fails_loudly(host):
    report = sr.restore_service(None, host, RESTORE)
    assert codes(report) == {"NO_ORIGINAL_RECORDED"} and host.chats == []
