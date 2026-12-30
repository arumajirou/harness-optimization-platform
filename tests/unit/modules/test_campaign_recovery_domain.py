"""Recovery-campaign domain rules: RED-first negative tests for R03/R04/R07/R10/R11.

Pure logic only: no subprocess, no filesystem, no GPU.
"""

from optimizer_platform.modules.benchmarks import campaign as c


# ------------------------------------------------------------ R10 resume semantics


def test_blocked_transient_is_retryable_permanent_is_not():
    assert c.classify_blocked_reason(["GPU not free within 600s"]) == "transient"
    assert c.classify_blocked_reason(["probe inference failed: timeout"]) == "transient"
    assert (
        c.classify_blocked_reason(["model registration not found; not invented"])
        == "permanent"
    )
    assert c.classify_blocked_reason(["missing files: ['/x.gguf']"]) == "permanent"
    assert (
        c.classify_blocked_reason(["rank_total=304 exceeds engine limit 256"])
        == "permanent"
    )
    assert (
        c.classify_blocked_reason(["speculative decoding cannot be enabled"])
        == "permanent"
    )
    # unknown reasons are permanent: never burn retries on them
    assert c.classify_blocked_reason(["something nobody has seen"]) == "permanent"
    # any permanent marker wins over transient markers
    assert (
        c.classify_blocked_reason(["GPU not free", "context reduced: 524288 vs 262144"])
        == "permanent"
    )


def test_resume_keeps_verified_and_permanent_blocked_but_retries_transient():
    keep = {"status": c.PASSED, "reasons": []}
    assert c.resume_action(keep) == "keep"
    keep2 = {"status": c.PARTIAL, "reasons": []}
    assert c.resume_action(keep2) == "keep"
    keep3 = {"status": c.BLOCKED, "reasons": ["model registration not found"]}
    assert c.resume_action(keep3) == "keep"
    retry = {"status": c.BLOCKED, "reasons": ["GPU not free within 600s"]}
    assert c.resume_action(retry) == "retry"
    retry2 = {"status": c.NOT_EXECUTED, "reasons": ["deadline or stop signal"]}
    assert c.resume_action(retry2) == "retry"
    retry3 = {"status": c.FAILED, "reasons": ["service did not become healthy"]}
    assert c.resume_action(retry3) == "retry"


def test_blocked_never_counts_as_completed():
    recs = [
        {
            "config_id": "a",
            "family": "swift",
            "status": c.BLOCKED,
            "reasons": ["GPU not free within 600s"],
        },
        {"config_id": "b", "family": "swift", "status": c.PASSED},
    ]
    summary = c.aggregate(recs)
    assert summary["completed"] == 1
    assert summary["counts"][c.BLOCKED] == 1


def test_dedupe_latest_record_per_config_wins():
    recs = [
        {
            "config_id": "a",
            "status": c.BLOCKED,
            "reasons": ["GPU not free within 600s"],
            "n": 1,
        },
        {"config_id": "b", "status": c.PASSED, "n": 2},
        {"config_id": "a", "status": c.PASSED, "n": 3},
    ]
    latest = c.dedupe_latest(recs)
    assert [r["config_id"] for r in latest] == ["a", "b"]
    assert latest[0]["status"] == c.PASSED and latest[0]["n"] == 3


# ------------------------------------------------------------ R03/R04 fail-fast decisions


def test_stop_phase_outcome_failure_aborts_campaign():
    assert c.stop_phase_outcome(stopped=True) == "CONTINUE"
    assert c.stop_phase_outcome(stopped=False) == "ABORT"


def test_gpu_ownership_action_foreign_process_aborts_whole_campaign():
    # A GPU process the campaign does not own is a shared-ownership failure:
    # it stops the entire campaign, not merely one configuration.
    assert c.gpu_ownership_action(owned_by_campaign=True) == "PROCEED"
    assert c.gpu_ownership_action(owned_by_campaign=False) == "ABORT"
    assert c.gpu_ownership_action(unknown=True) == "ABORT"  # UNKNOWN is never FREE


def test_gpu_wait_retry_budget_is_two():
    assert (
        c.gpu_wait_action(
            retries_used=0, remaining_s=600.0, deadline_remaining_s=3600.0
        )
        == "WAIT"
    )
    assert (
        c.gpu_wait_action(
            retries_used=2, remaining_s=600.0, deadline_remaining_s=3600.0
        )
        == "ABORT"
    )
    # never repeat a 600s wait that the deadline cannot afford
    assert (
        c.gpu_wait_action(retries_used=0, remaining_s=600.0, deadline_remaining_s=100.0)
        == "ABORT"
    )


def test_no_progress_stall_after_three_cycles():
    assert c.no_progress_stall(2) is False
    assert c.no_progress_stall(3) is True
    assert c.no_progress_stall(4) is True


# ------------------------------------------------------------ fair screening order


class _E:
    def __init__(self, family, ctx):
        self.family = family
        self.context = ctx


def test_fair_order_interleaves_families():
    entries = [_E("swift", x) for x in (1, 2, 3)] + [
        _E("muse", x) for x in (1, 2, 3, 4)
    ]
    order = c.fair_order(entries)
    fams = [e.family for e in order]
    assert fams == ["swift", "muse", "swift", "muse", "swift", "muse", "muse"]


# ------------------------------------------------------------ R07 watchdog identity


def test_watchdog_identity_requires_pid_starttime_cmdline_cgroup():
    captured = {
        "pid": 42,
        "starttime": 111,
        "cmdline_marker": "/campaign-x",
        "cgroup": "/user.slice/a",
    }
    assert c.watchdog_identity_matches(captured, dict(captured)) is True
    # worker died and PID was reused by an unrelated process
    reused = dict(
        captured, starttime=222, cmdline_marker="/other/thing", cgroup="/user.slice/b"
    )
    assert c.watchdog_identity_matches(captured, reused) is False
    assert c.watchdog_identity_matches(captured, None) is False


def test_watchdog_never_kills_by_port_alone():
    # port is not an identity field: a process on the campaign port that does
    # not match the recorded identity must never be killed.
    captured = {
        "pid": 42,
        "starttime": 111,
        "cmdline_marker": "/campaign-x",
        "cgroup": "/user.slice/a",
    }
    port_only = {
        "pid": 99,
        "starttime": 333,
        "cmdline_marker": "unrelated",
        "cgroup": "/other",
    }
    assert c.watchdog_identity_matches(captured, port_only) is False


# ------------------------------------------------------------ R11 evidence integrity


def test_mutable_telemetry_is_not_immutable_evidence():
    assert c.is_immutable_evidence("results.jsonl") is True
    assert c.is_immutable_evidence("manifest.json") is True
    assert c.is_immutable_evidence("snapshot.json") is True
    assert c.is_immutable_evidence("RESTORE_VERIFICATION.json") is True
    assert c.is_immutable_evidence("REPORT_JA.md") is True
    assert (
        c.is_immutable_evidence("benchmark_summary.json") is False
    )  # regenerated telemetry
    assert c.is_immutable_evidence("RUN_STATE.json") is False
    assert c.is_immutable_evidence("progress.txt") is False
    assert c.is_immutable_evidence("status.txt") is False
    assert c.is_immutable_evidence("stage.txt") is False
    assert c.is_immutable_evidence("worker.log") is False
    assert c.is_immutable_evidence("run-latest.txt") is False
    # the checksum manifest itself is always excluded
    assert c.is_immutable_evidence("SHA256SUMS") is False


def test_verify_evidence_detects_mismatch_and_missing():
    hashes = {"results.jsonl": "aaa", "manifest.json": "bbb"}
    assert (
        c.verify_evidence(
            hashes, lambda n: {"results.jsonl": "aaa", "manifest.json": "bbb"}.get(n)
        )
        == []
    )
    bad = c.verify_evidence(hashes, lambda n: {"results.jsonl": "zzz"}.get(n))
    assert bad == ["results.jsonl", "manifest.json"]  # changed + missing
    changed = c.verify_evidence(
        hashes, lambda n: "aaa" if n == "results.jsonl" else None
    )
    assert changed == ["manifest.json"]


# ------------------------------------------------------------ R09 deadline


def test_deadline_is_monotonic_and_clamps():
    d = c.Deadline(started_at=100.0, budget_seconds=3600.0, reserve_seconds=1800.0)
    assert d.expired(100.0 + 3600.0) is True
    assert d.work_cutoff(100.0 + 1800.0) is True  # reserve reached: no new config
    assert d.work_cutoff(100.0 + 1799.0) is False
    assert c.clamp_timeout(900.0, remaining_s=120.0) == 120.0
    assert c.clamp_timeout(900.0, remaining_s=5000.0) == 900.0
    assert (
        c.clamp_timeout(900.0, remaining_s=0.0) <= 0.0
        or c.clamp_timeout(900.0, remaining_s=-5.0) >= 0.0
    )


# ------------------------------------------------------------ phase-4 acceptance gates


def test_acceptance_gate_requires_both_families_drafts_and_restore():
    good = [
        {
            "family": "swift",
            "status": c.PARTIAL,
            "draft": {"drafts_offered": 10, "drafts_accepted": 4},
        },
        {
            "family": "muse",
            "status": c.PARTIAL,
            "draft": {"drafts_offered": 8, "drafts_accepted": 2},
        },
    ]
    assert (
        c.acceptance_gate_decision(stop_ok=True, records=good, restore_ok=True)
        == "PROCEED"
    )
    assert (
        c.acceptance_gate_decision(stop_ok=False, records=good, restore_ok=True)
        == "ABORT"
    )
    assert (
        c.acceptance_gate_decision(stop_ok=True, records=good, restore_ok=False)
        == "ABORT"
    )
    one_family = [good[0]]
    assert (
        c.acceptance_gate_decision(stop_ok=True, records=one_family, restore_ok=True)
        == "ABORT"
    )
    no_drafts = [
        {
            "family": "swift",
            "status": c.BLOCKED,
            "reasons": ["no draft tokens proposed"],
        },
        {
            "family": "muse",
            "status": c.BLOCKED,
            "reasons": ["no draft tokens proposed"],
        },
    ]
    assert (
        c.acceptance_gate_decision(stop_ok=True, records=no_drafts, restore_ok=True)
        == "ABORT"
    )
    zero_offered = [
        {"family": "swift", "draft": {"drafts_offered": 0}},
        {"family": "muse", "draft": {"drafts_offered": 5}},
    ]
    assert (
        c.acceptance_gate_decision(stop_ok=True, records=zero_offered, restore_ok=True)
        == "PROCEED"
    )


# ------------------------------------------------------------ reuse of earlier attempts


def _record(**kw):
    return {
        "config_id": "a",
        "status": c.PASSED,
        "score": 1.0,
        "fingerprint": {"cmd": "x"},
        "attempt": 1,
        "screening": {
            "tasks": [
                {"task": "t1", "passed": True, "error": None},
                {"task": "t2", "passed": False, "error": None},
            ]
        },
        **kw,
    }


def _select(*records, fingerprint=None):
    return c.select_reusable(
        list(records), lambda cid: fingerprint or {"cmd": "x"}, ["t1", "t2"]
    )


def test_verified_attempt_with_identical_fingerprint_is_reused():
    reusable, rejected = _select(_record())
    assert list(reusable) == ["a"] and rejected == {}


def test_measurements_are_rejected_with_a_reason():
    tasks = _record()["screening"]["tasks"]
    cases = {
        "no fingerprint": _record(fingerprint=None),
        "fingerprint differs: cmd": _record(fingerprint={"cmd": "old"}),
        "incomplete tasks: ['t2']": _record(screening={"tasks": tasks[:1]}),
        "task errors: ['t1']": _record(
            screening={"tasks": [{**tasks[0], "error": "timeout"}, tasks[1]]}
        ),
        "status FAILED is retried": _record(status=c.FAILED),
    }
    for reason, record in cases.items():
        reusable, rejected = _select(record)
        assert reusable == {} and rejected["a"] == reason


def test_permanent_block_is_reused_but_campaign_abort_is_retried():
    blocked = _record(
        status=c.BLOCKED,
        reasons=["rank_total=304 exceeds engine limit 256"],
        screening=None,
    )
    assert "a" in _select(blocked)[0]
    aborted = _record(
        status=c.BLOCKED,
        reasons=["campaign abort: GPU ownership changed; refuse"],
        screening=None,
    )
    assert c.resume_action(aborted) == "retry"
    assert _select(aborted)[0] == {}


def test_later_failure_does_not_discard_an_earlier_valid_measurement():
    reusable, _ = _select(_record(), _record(status=c.FAILED, attempt=2))
    assert reusable["a"]["attempt"] == 1
