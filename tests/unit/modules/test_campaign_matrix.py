"""Matrix enumeration, identity and classification: pure domain, no GPU."""

import pytest

from optimizer_platform.modules.benchmarks import campaign as c


def router_yaml(family: str, profiles: list[str]) -> str:
    lines = ["models:"]
    ctxs = [131072, 196608, 262144, 524288]
    suffix = {131072: "128k", 196608: "192k", 262144: "256k", 524288: "512k"}
    if family == "swift":
        normal = [f"swift-qwen4-35b-a3b-nvfp4-basalt-{suffix[x]}" for x in ctxs]
        allv = [f"swift-all-adapters-{suffix[x]}" for x in ctxs]
    else:
        normal = [f"muse-glimmer-1.5-30b-stq3.00bpw-basalt-{suffix[x]}" for x in ctxs]
        allv = [f"muse-all-adapters-{suffix[x]}" for x in ctxs]
    selected = [f"{family}-selected-{p}-{suffix[x]}" for p in profiles for x in ctxs]
    for name in [*normal, *allv, *selected]:
        lines += [
            f"  {name}:",
            f"    cmd: /lease.sh 19199 -- /venv/bin/python launch-basalt.py /rel /cfg/{name}.json 19199",
            "    proxy: http://127.0.0.1:19199",
            "    metadata:",
            "      runtime: Basalt",
            f"      context_length: {int(name.rsplit('-', 1)[1][:-1]) * 1024}",
        ]
    return "\n".join(lines) + "\n"


SWIFT = router_yaml(
    "swift", ["jafix", "langleak", "efficient", "harness", "balanced", "langlock"]
)
MUSE = router_yaml(
    "muse",
    [
        "hermes",
        "pi-v4",
        "crowbe",
        "crowbe-v2",
        "coder",
        "japanese",
        "balanced",
        "terminal",
    ],
)


def test_enumerate_counts_seventy_two():
    entries = c.enumerate_matrix({"swift": SWIFT, "muse": MUSE})
    assert len(entries) == 72
    swift = [e for e in entries if e.family == "swift"]
    muse = [e for e in entries if e.family == "muse"]
    assert len(swift) == 32 and len(muse) == 40
    for fam, n in ((swift, 6), (muse, 8)):
        variants = {e.variant for e in fam}
        assert variants == {"normal", "all", "selected"}
        profiles = {e.profile for e in fam if e.variant == "selected"}
        assert len(profiles) == n
        ctxs = {e.context for e in fam}
        assert ctxs == {131072, 196608, 262144, 524288}


def test_entry_identity_and_paths():
    entries = c.enumerate_matrix({"swift": SWIFT, "muse": MUSE})
    e = next(x for x in entries if x.config_id == "swift-selected-jafix-512k")
    assert e.variant == "selected" and e.profile == "jafix" and e.context == 524288
    assert "/cfg/swift-selected-jafix-512k.json" in e.cmd
    assert e.port == 19199


def test_family_with_fewer_profiles_reports_unregistered():
    entries = c.enumerate_matrix(
        {"swift": SWIFT, "muse": router_yaml("muse", ["hermes"])}
    )
    assert len(entries) == 72
    unregistered = [e for e in entries if not e.registered]
    assert len(unregistered) == 28  # muse: 7 missing profiles x 4 contexts
    assert all(e.family == "muse" for e in unregistered)


def test_unregistered_service_is_blocked_not_invented():
    yaml_text = SWIFT.replace(
        "  swift-all-adapters-512k:", "  swift-all-adapters-999k:"
    )
    entries = c.enumerate_matrix({"swift": yaml_text, "muse": MUSE})
    missing = next(e for e in entries if e.config_id == "swift-all-adapters-512k")
    assert missing.registered is False and missing.cmd == ""
    assert c.matrix_status(missing) == c.BLOCKED


def test_malformed_yaml_raises():
    with pytest.raises(ValueError):
        c.enumerate_matrix({"swift": "not: [a: b\n", "muse": MUSE})


class TestDeadline:
    def test_remaining_and_expiry(self):
        d = c.Deadline(started_at=1000.0, budget_seconds=3600.0, reserve_seconds=600.0)
        assert d.remaining(1060.0) == pytest.approx(3540.0)
        assert not d.expired(3000.0)
        assert d.expired(4700.0)  # past budget
        assert d.work_cutoff(2000.0) is False
        assert d.work_cutoff(4600.0) is True  # inside reserve: no new work

    def test_retry_does_not_extend(self):
        d = c.Deadline(started_at=0.0, budget_seconds=100.0)
        d.note_retry(10.0)
        d.note_retry(50.0)
        assert d.budget_seconds == 100.0
        assert d.remaining(60.0) == pytest.approx(40.0)


class TestClassification:
    def test_rank_limit_is_blocked_not_relabelled(self):
        reasons = c.classify_load(
            expected_adapters=("a", "b"),
            loaded_adapters=("a",),
            rank_total=304,
            rank_limit=256,
            spec_offered=8,
            spec_enabled=True,
            context_requested=131072,
            context_loaded=131072,
        )
        assert reasons and any("rank" in r for r in reasons)
        assert c.classify_run(status="passed", load_reasons=reasons) == c.BLOCKED

    def test_spec_zero_is_blocked_not_silent_fallback(self):
        reasons = c.classify_load(
            expected_adapters=(),
            loaded_adapters=(),
            rank_total=0,
            rank_limit=None,
            spec_offered=8,
            spec_enabled=False,
            context_requested=131072,
            context_loaded=131072,
        )
        assert reasons and all("spec" in r for r in reasons)

    def test_context_reduction_is_blocked(self):
        reasons = c.classify_load(
            expected_adapters=(),
            loaded_adapters=(),
            rank_total=0,
            rank_limit=None,
            spec_offered=8,
            spec_enabled=True,
            context_requested=524288,
            context_loaded=262144,
        )
        assert any("context" in r for r in reasons)

    def test_clean_load_passes(self):
        assert (
            c.classify_load(
                expected_adapters=("a",),
                loaded_adapters=("a",),
                rank_total=8,
                rank_limit=256,
                spec_offered=8,
                spec_enabled=True,
                context_requested=131072,
                context_loaded=131072,
            )
            == ()
        )

    def test_missing_dataset_is_blocked(self):
        reasons = c.classify_dataset(available=False)
        assert reasons
        assert c.classify_run(status="passed", dataset_reasons=reasons) == c.BLOCKED
        assert c.classify_dataset(available=True) == ()

    def test_japanese_labels(self):
        assert c.JA_LABELS[c.PLANNED] == "未実行"
        assert c.JA_LABELS[c.BLOCKED] == "保留・阻害"
        assert c.JA_LABELS[c.FAILED] == "失敗"
        assert c.JA_LABELS[c.PASSED] == "検証済み"
        assert c.JA_LABELS[c.PARTIAL] == "部分検証済み"


# ------------------------------------------------------------ Mistral 5 Nano registry extension

def nano_yaml(exclude: str | None = None) -> str:
    ctxs = {131072: "128k", 196608: "192k", 262144: "256k", 524288: "512k"}
    lines = ["models:"]
    for ctx, suffix in ctxs.items():
        if suffix == exclude:
            continue
        lines += [
            f"  nemo-{suffix}:",
            f"    cmd: /model-launchers/nemo-{suffix}.sh",
            f"    proxy: http://127.0.0.1:{18096 + list(ctxs).index(ctx)}",
            "    metadata:",
            "      runtime: Basalt",
            f"      context_length: {ctx}",
        ]
    return "\n".join(lines) + "\n"


def test_enumerate_counts_with_nano_family():
    entries = c.enumerate_matrix({"swift": SWIFT, "muse": MUSE, "nano": nano_yaml()})
    assert len(entries) == 76
    nano = [e for e in entries if e.family == "nano"]
    assert len(nano) == 4
    assert {e.variant for e in nano} == {"base"}
    assert {e.context for e in nano} == {131072, 196608, 262144, 524288}
    assert all(e.registered and e.cmd for e in nano)


def test_nano_entry_without_registration_is_blocked_not_invented():
    entries = c.enumerate_matrix({"swift": SWIFT, "muse": MUSE,
                                  "nano": nano_yaml(exclude="256k")})
    nano = [e for e in entries if e.family == "nano"]
    missing = [e for e in nano if e.context == 262144]
    assert len(missing) == 1 and not missing[0].registered and missing[0].cmd == ""


def test_nano_only_enumerated_when_provided():
    entries = c.enumerate_matrix({"swift": SWIFT, "muse": MUSE})
    assert len(entries) == 72
    assert not any(e.family == "nano" for e in entries)


def test_adapter_status_distinguishes_unsupported_from_untested():
    assert c.adapter_status("nano") == "UNSUPPORTED"
    assert c.adapter_status("swift") == "UNTESTED"
    assert c.adapter_status("muse") == "UNTESTED"


def test_progress_lines_use_dynamic_total():
    lines = c.progress_lines({"completed": 3, "total": 76})
    assert any("3/76" in line for line in lines)
    lines2 = c.progress_lines({"completed": 3})
    assert any("完了設定" in line and "不明" in line for line in lines2)
