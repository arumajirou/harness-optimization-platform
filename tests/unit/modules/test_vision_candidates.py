"""Vision configuration candidates: isolated, baseline-preserving, metadata-only.

The production Basalt config is never modified: candidates are derived copies
whose deltas are declared and whose status is always METADATA_ONLY. Static
inspection is never live inference evidence.
"""
import hashlib
import json

from optimizer_platform.modules.benchmarks.vision_candidates import (
    STATUS_METADATA_ONLY,
    build_candidates,
    validate_candidate,
)

BASELINE = {
    "version": 2,
    "server": {"host": "127.0.0.1"},
    "engine": {
        "max-context": 524288,
        "kv": "nvfp4",
        "expert-cache": "auto",
        "pool-workers": 6,
        "max-running": 1,
        "spec": 8,
        "vram-reserve-mib": 768,
        "drafter": "dflash2",
        "ple-io": "ram",
    },
    "models": [
        {
            "alias": "swift-qwen4-35b-a3b-lora-opt-20261230194527-3039644-512k",
            "model": "/mnt/e/env/models/ThinkingCap-Qwen4-35B-A3B-Basalt/ThinkingCap-Qwen4-35B-A3B-NVFP4.basalt",
            "adapter": [
                {
                    "file": "/adapters/R32/adapter_model.safetensors",
                    "scale": 1.0,
                    "layers": [0, 9],
                }
            ],
        }
    ],
}

SHA = hashlib.sha256(json.dumps(BASELINE, sort_keys=True).encode()).hexdigest()


def candidates(exe_exists=True):
    return build_candidates(
        BASELINE, baseline_sha256=SHA,
        vision_exe_exists=(lambda p: exe_exists),
        release_root="/rel/v0.12.0",
    )


def test_candidate_names():
    names = [c.name for c in candidates()]
    assert "text-baseline-512k" in names
    for ctx in (131072, 196608, 262144, 524288):
        assert f"vision-dynamic-{ctx // 1024}k" in names
    assert "vision-cpu-512k" in names
    assert "vision-sidecar-gpu0-512k" in names
    assert "vision-external-512k" in names
    assert "vision-elastic-512k" in names


def test_baseline_candidate_is_unchanged():
    base = next(c for c in candidates() if c.name == "text-baseline-512k")
    assert base.config == BASELINE
    assert base.deltas == ()


def test_candidates_preserve_baseline_engine_settings():
    for cand in candidates():
        for key, value in BASELINE["engine"].items():
            if key in ("max-context",):
                continue  # context ladder candidates may lower it
            assert cand.config["engine"][key] == value, cand.name
        # LoRA R32 layers 0-9 scale 1.0 and the model path survive every candidate
        assert cand.config["models"][0]["model"] == BASELINE["models"][0]["model"]
        adapter = cand.config["models"][0]["adapter"][0]
        assert adapter["scale"] == 1.0 and adapter["layers"] == [0, 9]


def test_context_ladder_candidates_lower_max_context_only():
    cand = next(c for c in candidates() if c.name == "vision-dynamic-128k")
    assert cand.config["engine"]["max-context"] == 131072
    assert "engine.max-context" in cand.deltas


def test_vision_modes_are_valid():
    dyn = next(c for c in candidates() if c.name == "vision-dynamic-512k")
    assert dyn.config["models"][0]["vision"] == "dynamic"
    cpu = next(c for c in candidates() if c.name == "vision-cpu-512k")
    assert cpu.config["models"][0]["vision"] == "cpu"
    side = next(c for c in candidates() if c.name == "vision-sidecar-gpu0-512k")
    assert side.config["models"][0]["vision"] == "0"


def test_external_candidate_requires_the_sidecar_executable():
    present = [c for c in candidates(exe_exists=True)
               if c.name == "vision-external-512k"]
    assert len(present) == 1
    assert present[0].config["engine"]["vision-external"] is True
    assert present[0].config["models"][0]["vision-exe"].endswith("basalt-vision")
    absent = [c for c in candidates(exe_exists=False)
              if c.name == "vision-external-512k"]
    assert absent == []


def test_elastic_candidate_is_flagged_schema_restricted():
    cand = next(c for c in candidates() if c.name == "vision-elastic-512k")
    assert cand.config["engine"]["vram-elastic"] is True
    assert any("Flash-Next" in note for note in cand.notes)


def test_status_is_never_live_evidence():
    for cand in candidates():
        assert cand.status == STATUS_METADATA_ONLY
        assert SHA in "".join(cand.evidence)


def test_validate_candidate_rejects_engine_drift():
    cand = next(c for c in candidates() if c.name == "vision-dynamic-512k")
    drifted = json.loads(json.dumps(cand.config))
    drifted["engine"]["spec"] = 4  # undeclared change to a baseline setting
    problems = validate_candidate(drifted, baseline=BASELINE,
                                  declared={"models[0].vision"})
    assert any("spec" in p for p in problems)


def test_validate_candidate_rejects_invalid_vision_value():
    bad = json.loads(json.dumps(BASELINE))
    bad["models"][0]["vision"] = "maybe"
    problems = validate_candidate(bad, baseline=BASELINE, declared=set())
    assert problems