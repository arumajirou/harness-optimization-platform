"""Slice 5a (RED first): acceptance matrix classification and GPU ownership
verdict — pure logic, no subprocess, no network."""
from __future__ import annotations

from optimizer_platform.modules.model_gateway.domain import (
    Availability,
    ModelEntry,
    SourceKind,
    VerificationStatus,
)
from optimizer_platform.modules.model_gateway.gpu import GpuVerdict, gpu_verdict
from optimizer_platform.modules.model_gateway.matrix import build_matrix, target_of

ROW_TARGETS = ("swift-base", "swift-lora", "muse-base", "muse-adapter", "nano-base", "nano-adapter")


def _entry(model_id: str, source: SourceKind, ctx: int = 196608, tool: bool = True,
           availability: Availability = Availability.REGISTERED) -> ModelEntry:
    return ModelEntry(
        provider_id="router" if source is SourceKind.ROUTER else "local-192k",
        model_id=model_id,
        display_name=model_id,
        base_url="http://127.0.0.1:19091/v1",
        api_protocol="openai-completions",
        context_length=ctx,
        max_output_tokens=4096,
        modalities=("text",),
        tool_call_support=tool,
        reasoning_support=False,
        reasoning_effort_options=(),
        quantization=None,
        runtime=None,
        adapter_id=None,
        adapter_applied=None,
        authentication_reference=None,
        availability=availability,
        verification_status=VerificationStatus.UNVERIFIED,
        source=source,
    )


def test_target_of_classifies_known_id_shapes() -> None:
    assert target_of("swift-qwen4-35b-a3b-nvfp4-basalt-192k") == "swift-base"
    assert target_of("qwen4-35b-a3b-nvfp4-basalt-512k") == "swift-base"
    assert target_of("swift-selected-jafix-192k") == "swift-lora"
    assert target_of("swift-all-adapters-128k") == "swift-lora"
    assert target_of("swift-qwen4-35b-a3b-lora-opt-20261230194527-3039644-512k") == "swift-lora"
    assert target_of("thinkingcap-qwen4-35b-a3b-nvfp4-basalt-optimized-512k") == "swift-lora"
    assert target_of("muse-glimmer-192k") == "muse-base"
    assert target_of("muse-glimmer-1.5-30b-stq3.00bpw-basalt-128k") == "muse-base"
    assert target_of("muse-selected-hermes-192k") == "muse-adapter"
    assert target_of("muse-all-adapters-512k") == "muse-adapter"
    assert target_of("nemo-192k") == "nano-base"
    assert target_of("nemo-512k") == "nano-base"
    assert target_of("deepseek-v4-1-flash-1214-ud-iq1-m-basalt-192k") is None


def test_matrix_rows_cover_all_targets_and_never_pass_unsupported() -> None:
    catalog = [_entry("swift-qwen4-35b-a3b-nvfp4-basalt-192k", SourceKind.ROUTER)]
    apps = {
        "opencode": [_entry("swift-qwen4-35b-a3b-nvfp4-basalt-192k", SourceKind.OPENCODE)],
        "dsh": [],
        "hermes": [],
    }
    matrix = build_matrix(catalog=catalog, apps=apps, live_results={})
    assert {row["target"] for row in matrix["rows"]} == set(ROW_TARGETS)
    for row in matrix["rows"]:
        for cell in row["cells"].values():
            assert cell["status"] in {"VERIFIED", "PARTIALLY_VERIFIED", "BLOCKED", "FAILED", "NOT_APPLICABLE"}
            if cell["status"] == "VERIFIED":
                # nothing may claim VERIFIED without live evidence in this suite
                raise AssertionError("static data must not yield VERIFIED")


def test_matrix_marks_missing_registration_blocked_and_absent_target_na() -> None:
    catalog = [
        _entry("swift-qwen4-35b-a3b-nvfp4-basalt-192k", SourceKind.ROUTER),
        _entry("nemo-192k", SourceKind.ROUTER),
    ]
    apps = {
        "opencode": [_entry("swift-qwen4-35b-a3b-nvfp4-basalt-192k", SourceKind.OPENCODE),
                     _entry("nemo-192k", SourceKind.OPENCODE)],
        "dsh": [_entry("swift-qwen4-35b-a3b-nvfp4-basalt-192k", SourceKind.DSH)],
        "hermes": [],
    }
    matrix = build_matrix(catalog=catalog, apps=apps, live_results={})
    rows = {row["target"]: row for row in matrix["rows"]}
    # swift base: registered in opencode+dsh, missing hermes -> discovery blocked there
    assert rows["swift-base"]["cells"]["opencode_discovery"]["status"] == "PARTIALLY_VERIFIED"
    assert rows["swift-base"]["cells"]["dsh_discovery"]["status"] == "PARTIALLY_VERIFIED"
    assert rows["swift-base"]["cells"]["hermes_discovery"]["status"] == "BLOCKED"
    # no nano/swift-lora models anywhere in catalog -> NOT_APPLICABLE, never PASS
    assert rows["nano-adapter"]["cells"]["opencode_discovery"]["status"] == "NOT_APPLICABLE"
    assert rows["swift-lora"]["cells"]["opencode_discovery"]["status"] == "NOT_APPLICABLE"


def test_matrix_live_result_can_raise_cell_to_verified() -> None:
    catalog = [_entry("swift-qwen4-35b-a3b-nvfp4-basalt-192k", SourceKind.ROUTER, availability=Availability.LOADED)]
    apps = {"opencode": [_entry("swift-qwen4-35b-a3b-nvfp4-basalt-192k", SourceKind.OPENCODE)],
            "dsh": [], "hermes": []}
    live = {("opencode", "swift-base", "inference"): {"status": "VERIFIED", "evidence": "run-1"}}
    matrix = build_matrix(catalog=catalog, apps=apps, live_results=live)
    rows = {row["target"]: row for row in matrix["rows"]}
    assert rows["swift-base"]["cells"]["opencode_inference"]["status"] == "VERIFIED"


def test_context_cell_compares_same_model_across_apps() -> None:
    catalog = [_entry("swift-qwen4-test-192k", SourceKind.ROUTER, ctx=196608)]
    same = {"opencode": [_entry("swift-qwen4-test-192k", SourceKind.OPENCODE, ctx=196608)],
            "dsh": [_entry("swift-qwen4-test-192k", SourceKind.DSH, ctx=196608)],
            "hermes": []}
    matrix = build_matrix(catalog=catalog, apps=same, live_results={})
    row = matrix["rows"][0]
    assert row["target"] == "swift-base"
    assert row["cells"]["context_config"]["status"] == "PARTIALLY_VERIFIED"
    diff = {"opencode": [_entry("swift-qwen4-test-192k", SourceKind.OPENCODE, ctx=196608)],
            "dsh": [_entry("swift-qwen4-test-192k", SourceKind.DSH, ctx=65536)],
            "hermes": []}
    matrix = build_matrix(catalog=catalog, apps=diff, live_results={})
    assert matrix["rows"][0]["cells"]["context_config"]["status"] == "BLOCKED"
    single = {"opencode": [_entry("swift-qwen4-test-192k", SourceKind.OPENCODE, ctx=196608)],
              "dsh": [], "hermes": []}
    matrix = build_matrix(catalog=catalog, apps=single, live_results={})
    assert matrix["rows"][0]["cells"]["context_config"]["status"] == "BLOCKED"


def test_gpu_verdict_exclusive_policy() -> None:
    # campaign active -> never free
    v = gpu_verdict(campaign_active=True, loaded_models=["m"], lease_held_by=None,
                    other_gpu_processes=[], external_client_loaded=None)
    assert not v.free and v.campaign_active
    # another client's model loaded -> not free
    v = gpu_verdict(campaign_active=False, loaded_models=["swift-x"], lease_held_by=None,
                    other_gpu_processes=[], external_client_loaded="swift-x")
    assert not v.free and "external" in v.reason
    # clean: nothing loaded, no lease, no processes
    v = gpu_verdict(campaign_active=False, loaded_models=[], lease_held_by=None,
                    other_gpu_processes=[], external_client_loaded=None)
    assert v.free
    # our own lease only -> free for us
    v = gpu_verdict(campaign_active=False, loaded_models=[], lease_held_by="campaign",
                    other_gpu_processes=[], external_client_loaded=None)
    assert v.free
    assert isinstance(v, GpuVerdict)


def test_gpu_verdict_flags_contention_and_dead_processes() -> None:
    v = gpu_verdict(campaign_active=False, loaded_models=["a", "b"], lease_held_by=None,
                    other_gpu_processes=[{"pid": 1, "model": "a"}, {"pid": 2, "model": "b"}],
                    external_client_loaded="a")
    assert not v.free
    assert v.contention  # two engines on one 16GB card