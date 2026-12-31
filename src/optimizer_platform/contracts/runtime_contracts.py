"""Pydantic v2 canonical contracts for the runtime (Issue #60 spec §3 SDD).

Contract-first: these models generate the JSON Schemas under
contracts/schemas/runtime/ (scripts/gen_runtime_schemas.py) and are read back
by tests/contract/test_runtime_contracts.py. Identities are immutable and
fingerprintable: distinct adapter scales / contexts / engines yield distinct
canonical fingerprints (no silent alias substitution).
"""

from __future__ import annotations

import hashlib
import json
from typing import Optional

from pydantic import BaseModel, Field

_SHA = r"^[0-9a-f]{64}$"


class EngineIdentity(BaseModel):
    name: str = Field(min_length=1)
    version: str = Field(min_length=1)
    sha256: str = Field(pattern=_SHA)


class AdapterSpec(BaseModel):
    name: str = Field(min_length=1)
    sha256: str = Field(pattern=_SHA)
    scale: float = Field(gt=0)


class ResourceEstimate(BaseModel):
    vram_mib: int = Field(gt=0)
    startup_timeout_seconds: float = Field(gt=0)


class ModelSpec(BaseModel):
    model_id: str = Field(min_length=1)
    base_sha256: str = Field(pattern=_SHA)
    engine: EngineIdentity
    quantization: str = Field(min_length=1)
    context_tokens: int = Field(gt=0)
    kv_cache: str = Field(min_length=1)
    adapters: list[AdapterSpec] = Field(default_factory=list)
    argv_fingerprint: str = Field(pattern=_SHA)
    resource: ResourceEstimate

    def canonical_fingerprint(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class WorkerIdentity(BaseModel):
    unit_name: str = Field(min_length=1)
    pid: int = Field(gt=0)
    process_start_ticks: int = Field(ge=0)
    boot_id: str = Field(min_length=1)
    cgroup: str = Field(min_length=1)
    endpoint: str = Field(min_length=1)
    config_hash: str = Field(pattern=_SHA)


class GpuLease(BaseModel):
    gpu_uuid: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    request_id: Optional[str] = None
    generation: int = Field(ge=0)
    boot_id: str = Field(min_length=1)
    issued_at: float
    heartbeat_at: float
    expires_at: float
    state: str = Field(min_length=1)


class LifecycleCommand(BaseModel):
    command_id: str = Field(min_length=1)
    idempotency_key: str = Field(min_length=1)
    expected_generation: int = Field(ge=0)
    actor: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    deadline: float = Field(gt=0)
    approval_ref: Optional[str] = None


class LifecycleEvent(BaseModel):
    event_id: str = Field(min_length=1)
    correlation_id: str = Field(min_length=1)
    causation_id: Optional[str] = None
    previous_state: Optional[str] = None
    new_state: str = Field(min_length=1)
    evidence_refs: list[str] = Field(default_factory=list)


class InferenceRequest(BaseModel):
    request_id: str = Field(min_length=1)
    model_id: str = Field(min_length=1)
    deadline: float = Field(gt=0)
    cancel_token_ref: Optional[str] = None
    idempotency_key: str = Field(min_length=1)


class HealthReport(BaseModel):
    liveness: bool
    readiness: bool
    inference: bool
    model_fingerprint: Optional[str] = Field(default=None, pattern=_SHA)
    worker_identity: Optional[WorkerIdentity] = None
    lease_generation: Optional[int] = Field(default=None, ge=0)
    observed_at: float


CONTRACT_MODELS: dict[str, type[BaseModel]] = {
    "ModelSpec": ModelSpec,
    "WorkerIdentity": WorkerIdentity,
    "GpuLease": GpuLease,
    "LifecycleCommand": LifecycleCommand,
    "LifecycleEvent": LifecycleEvent,
    "InferenceRequest": InferenceRequest,
    "HealthReport": HealthReport,
}
