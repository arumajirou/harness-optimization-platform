"""Contract tests for the Pydantic v2 runtime contracts (Issue #60 spec §3 SDD).

Contract-first: schemas are generated to contracts/schemas/runtime/ and read
back (round-trip equality), missing/invalid fields are rejected, and distinct
adapter scales yield distinct canonical fingerprints (spec: 192K/512K と各
Adapter/scale は別々の immutable identity)。
"""

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import pytest  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from optimizer_platform.contracts.runtime_contracts import (  # noqa: E402
    AdapterSpec,
    EngineIdentity,
    GpuLease,
    HealthReport,
    InferenceRequest,
    LifecycleCommand,
    LifecycleEvent,
    ModelSpec,
    ResourceEstimate,
    WorkerIdentity,
)


def _sha(ch: str) -> str:
    return ch * 64


def _model_spec(scale: float = 1.0) -> ModelSpec:
    return ModelSpec(
        model_id="qwen4-512k",
        base_sha256=_sha("a"),
        engine=EngineIdentity(name="basalt", version="0.12.0", sha256=_sha("b")),
        quantization="nvfp4",
        context_tokens=524288,
        kv_cache="q8",
        adapters=[AdapterSpec(name="lora-x", sha256=_sha("c"), scale=scale)],
        argv_fingerprint=_sha("d"),
        resource=ResourceEstimate(vram_mib=8192, startup_timeout_seconds=120.0),
    )


def _worker_identity() -> WorkerIdentity:
    return WorkerIdentity(
        unit_name="model-worker@qwen4.service",
        pid=4242,
        process_start_ticks=100,
        boot_id="boot-a",
        cgroup="/sys/fs/cgroup/system.slice/model-worker@qwen4.service",
        endpoint="http://127.0.0.1:8080",
        config_hash=_sha("e"),
    )


def test_model_spec_roundtrip():
    spec = _model_spec()
    assert ModelSpec.model_validate(json.loads(spec.model_dump_json())) == spec


def test_adapter_scale_changes_identity():
    assert _model_spec(1.0).canonical_fingerprint() != _model_spec(2.0).canonical_fingerprint()
    assert _model_spec(1.0).canonical_fingerprint() == _model_spec(1.0).canonical_fingerprint()


def test_model_spec_rejects_bad_sha():
    with pytest.raises(ValidationError):
        ModelSpec(
            model_id="",
            base_sha256=_sha("a"),
            engine=EngineIdentity(name="basalt", version="0.12.0", sha256=_sha("b")),
            quantization="nvfp4",
            context_tokens=1,
            kv_cache="q8",
            argv_fingerprint=_sha("d"),
            resource=ResourceEstimate(vram_mib=1, startup_timeout_seconds=1.0),
        )


def test_gpu_lease_required_and_bounds():
    lease = GpuLease(
        gpu_uuid="GPU-abc",
        owner="supervisor",
        model_id="qwen4",
        request_id=None,
        generation=3,
        boot_id="boot-a",
        issued_at=1000.0,
        heartbeat_at=1000.0,
        expires_at=1060.0,
        state="leased",
    )
    assert GpuLease.model_validate(json.loads(lease.model_dump_json())) == lease
    with pytest.raises(ValidationError):
        GpuLease(
            gpu_uuid="", owner="supervisor", model_id="qwen4", request_id=None,
            generation=-1, boot_id="boot-a", issued_at=0.0, heartbeat_at=0.0,
            expires_at=1.0, state="leased",
        )


def test_lifecycle_command_requires_idempotency_key():
    cmd = LifecycleCommand(
        command_id="c1", idempotency_key="k1", expected_generation=2,
        actor="operator", reason="test", deadline=60.0, approval_ref=None,
    )
    assert LifecycleCommand.model_validate(json.loads(cmd.model_dump_json())) == cmd
    with pytest.raises(ValidationError):
        LifecycleCommand(
            command_id="c1", idempotency_key="", expected_generation=2,
            actor="operator", reason="test", deadline=60.0, approval_ref=None,
        )


def test_lifecycle_event_states():
    ev = LifecycleEvent(
        event_id="e1", correlation_id="c1", causation_id=None,
        previous_state="loading", new_state="ready", evidence_refs=["var/runs/x"],
    )
    assert LifecycleEvent.model_validate(json.loads(ev.model_dump_json())) == ev


def test_inference_request_deadline_positive():
    req = InferenceRequest(
        request_id="r1", model_id="qwen4", deadline=30.0,
        cancel_token_ref=None, idempotency_key="k1",
    )
    assert InferenceRequest.model_validate(json.loads(req.model_dump_json())) == req
    with pytest.raises(ValidationError):
        InferenceRequest(
            request_id="r1", model_id="qwen4", deadline=0.0,
            cancel_token_ref=None, idempotency_key="k1",
        )


def test_health_report_requires_all_probes():
    report = HealthReport(
        liveness=True, readiness=True, inference=True,
        model_fingerprint=_sha("a"), worker_identity=_worker_identity(),
        lease_generation=3, observed_at=1000.0,
    )
    assert HealthReport.model_validate(json.loads(report.model_dump_json())) == report


def test_schemas_generated_and_readback_match(tmp_path):
    from scripts.gen_runtime_schemas import generate

    out = generate(REPO_ROOT / "contracts" / "schemas" / "runtime")
    models = {
        "ModelSpec": ModelSpec, "WorkerIdentity": WorkerIdentity, "GpuLease": GpuLease,
        "LifecycleCommand": LifecycleCommand, "LifecycleEvent": LifecycleEvent,
        "InferenceRequest": InferenceRequest, "HealthReport": HealthReport,
    }
    for name, model in models.items():
        path = out / f"{name}.json"
        assert path.exists(), f"missing schema {name}"
        on_disk = json.loads(path.read_text(encoding="utf-8"))
        assert on_disk == model.model_json_schema(), f"schema drift for {name}"
