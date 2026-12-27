"""Fixed-version OSS adapter registry and honest integration status."""

from __future__ import annotations

from typing import Any

from optimizer_platform.contracts.harness import AdapterDescriptor


def _registration(
    adapter_id: str,
    source_url: str,
    revision: str,
    license_name: str,
    capabilities: set[str],
    stage: str,
    status: str,
    api: str,
    blocker: str | None,
) -> dict[str, Any]:
    return {
        "descriptor": AdapterDescriptor(
            id=adapter_id,
            source_url=source_url,
            revision=revision,
            license_status="verified" if license_name else "unverified",
            capabilities=frozenset(capabilities),
            integration_stage=stage,
        ),
        "license": license_name,
        "status": status,
        "api": api,
        "blocker": blocker,
    }


ADAPTER_REGISTRATIONS = (
    _registration(
        "optuna",
        "https://github.com/optuna/optuna",
        "aee308aaee8ef65e32143158d1acdddaa85ff950",
        "MIT",
        {"config_export", "cost_reporting", "ask_tell"},
        "I4",
        "VERIFIED_OFFLINE_MOCK_E2E",
        "optuna.study.Study.ask/tell; optuna==5.1.0 (tag v5.1.0)",
        None,
    ),
    _registration(
        "opik",
        "https://github.com/comet-ml/opik",
        "5129fc38d6fe8a06d34ccc420979b0e1694b82cd",
        "Apache-2.0",
        {"telemetry", "redaction", "deduplication"},
        "I2",
        "VERIFIED_FIXED_SDK_LOOPBACK_OFFLINE",
        "opik.Opik.trace/end/flush; opik==2.5.16",
        "Live Opik server, credentials, and I3/I4 live evaluation are not authorized or verified.",
    ),
    _registration(
        "strands",
        "https://github.com/strands-agents/evals",
        "8170dcdfaf4ef9cb1ce184b46e496a34e8a924be",
        "Apache-2.0",
        {"evaluation", "optimization"},
        "I0",
        "OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED",
        "strands_evals.optimization.Optimizer and Experiment APIs",
        "Optuna was selected as the first path; Strands adapter and optimization-extra offline test remain deferred.",
    ),
    _registration(
        "harness2",
        "https://github.com/google-research/harness2",
        "6868817518876de8fd170c6a8354daca273b6191",
        "Apache-2.0",
        {"harness_refinement", "propose_probe_compose"},
        "I0",
        "OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED",
        "harness2-demo CLI and Propose–Probe–Compose workflow",
        "Executor/benchmark dependencies, fixed-version offline run, and result mapping remain unverified.",
    ),
    _registration(
        "autoharness",
        "https://github.com/kayba-ai/autoharness",
        "7cfd52e12fe1d72a3e321da91a56433edfcb37c5",
        "MIT",
        {"harness_refinement", "benchmark_feedback"},
        "I0",
        "OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED",
        "autoharness optimize/generate-proposal CLI",
        "Target workspace, benchmark command, model credentials, and fixed-version contract run are unresolved.",
    ),
    _registration(
        "airbnb-aho",
        "https://github.com/airbnb/agent-harness-optimizer",
        "0d7652b42296c8df07532fa3787fc956250741e7",
        "Apache-2.0",
        {"prompt_optimization", "middleware_optimization"},
        "I0",
        "OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED",
        "agent_harness_optimizer.framework.benchmark.Benchmark API",
        "Benchmark datasets, model credentials, and fixed-version offline benchmark bridge are unresolved.",
    ),
    _registration(
        "agent-lightning",
        "https://github.com/microsoft/agent-lightning",
        "3c7741de4d2e5cc67878c28ac2b1f9729bd2b739",
        "MIT",
        {"training", "rollout", "checkpoint"},
        "I0",
        "OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED",
        "Agent Lightning Trainer/Rollout Controller/API Gateway training port",
        "GPU/verl/vLLM runtime, live training authorization, checkpoint evaluation, and cost accounting are unresolved.",
    ),
    _registration(
        "cisco-fapo",
        "https://github.com/cisco-foundation-ai/fully-automated-prompt-optimization",
        "2b00a751d278b4a7e770ffdd1af9a0e6597dc29c",
        "Apache-2.0",
        {"chain_optimization", "prompt_optimization"},
        "I0",
        "OFFICIAL_CONTRACT_REVIEWED_NOT_IMPLEMENTED",
        "python -m hephaestus.cli optimize and headless policy API",
        "Tenant configuration, API credentials, chain dataset, and fixed-version offline contract run are unresolved.",
    ),
)


def integration_status() -> list[dict[str, Any]]:
    result = []
    for registration in ADAPTER_REGISTRATIONS:
        item = registration["descriptor"].to_dict()
        item.update(
            license=registration["license"],
            status=registration["status"],
            api=registration["api"],
            blocker=registration["blocker"],
        )
        result.append(item)
    return result
