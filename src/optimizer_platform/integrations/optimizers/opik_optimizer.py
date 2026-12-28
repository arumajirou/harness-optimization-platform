"""Opik Optimizer suggestion bridge: real-SDK output -> standard CandidateProposal.

This module is the **proposal path** of F09.  It is deliberately separate from
the **observation path** (:mod:`optimizer_platform.integrations.telemetry.opik`,
``OpikEventSink``): the two stay distinct ports and are only integrated at the
application boundary, never merged.

The opik-optimizer SDK (pinned) is imported lazily and only inside this
adapter; the domain and contracts stay SDK-free.  The bridge translates one
SDK ``OptimizationResult`` (an optimized prompt plus its reported usage) into
the platform's standard ``CandidateProposal`` and a complete
``CandidateVersion`` configuration.

Cost discipline (R05/C05): generation cost (``candidate_generation``) and
evaluation cost (``judge``) are kept in **disjoint** ``CostBreakdown``
categories.  The SDK's own usage/cost figures are surfaced as evidence by
:func:`opik_optimizer_result_evidence`, never silently conflated with the
platform's micro-USD accounting; an undeclared category stays unknown.

The bridge rejects — never fabricates: a missing/malformed prompt, an empty
prompt mapping, malformed messages, a negative cost, protected or
non-searchable surfaces (via ``CandidateProposal``).  Nothing here promotes:
promotion stays a separate evaluated operation (DDD).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from optimizer_platform.contracts.candidate import (
    CandidateProposal,
    CandidateVersion,
    import_candidate_config,
)
from optimizer_platform.contracts.execution import CostBreakdown
from optimizer_platform.modules.optimization.domain import compose_candidate

_SOURCE = "agentopt"
_PROMPT_REF_PREFIX = "opikopt-"


def opik_optimizer_sdk_version() -> str:
    """Return the installed distribution version without importing the SDK."""

    try:
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as dist_version

        return dist_version("opik-optimizer")
    except PackageNotFoundError as exc:  # pragma: no cover - depends on extra
        raise RuntimeError(
            "opik-optimizer is not installed; install the pinned 'opik-optimizer' extra"
        ) from exc


def _validate_cost(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer of micro-USD")
    return value


def _canonical_messages(prompt: Any) -> list[dict[str, Any]]:
    """Normalize an SDK ``ChatPrompt`` (or a mapping of prompts) to messages.

    Accepts a real ``ChatPrompt`` (``to_dict()`` -> ``{"messages": [...]}``) or a
    plain mapping; rejects anything else rather than guessing a shape.
    """

    to_dict = getattr(prompt, "to_dict", None)
    if callable(to_dict):
        data = to_dict()
    elif isinstance(prompt, Mapping):
        data = dict(prompt)
    else:
        raise ValueError("opik-optimizer prompt must expose to_dict() or be a mapping")  # noqa: TRY004
    if not isinstance(data, Mapping):
        raise ValueError("opik-optimizer prompt payload must be a mapping")  # noqa: TRY004
    messages = data.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError("opik-optimizer prompt must carry a non-empty messages list")
    canonical: list[dict[str, Any]] = []
    for message in messages:
        if (
            not isinstance(message, Mapping)
            or "role" not in message
            or "content" not in message
        ):
            raise ValueError("opik-optimizer prompt messages need role and content")
        canonical.append({"role": message["role"], "content": message["content"]})
    return canonical


def prompt_ref_from_messages(messages: list[dict[str, Any]]) -> str:
    """Deterministic, JSON-safe reference for the optimized prompt content."""

    blob = json.dumps(
        messages, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    return f"{_PROMPT_REF_PREFIX}{digest}"


def _single_prompt(prompt: Any) -> Any:
    """Reduce an SDK prompt field (single prompt or mapping of prompts)."""

    if prompt is None:
        raise ValueError("opik-optimizer result must carry an optimized prompt")
    if isinstance(prompt, Mapping):
        if not prompt:
            raise ValueError("opik-optimizer prompt mapping is empty")
        return next(iter(prompt.values()))
    return prompt


def proposal_from_opik_optimizer_result(
    result: Any,
    parent: CandidateVersion,
    *,
    source: str = _SOURCE,
    generation_cost_micro_usd: int | None = None,
    evaluation_cost_micro_usd: int | None = None,
) -> CandidateProposal:
    """Translate one opik-optimizer ``OptimizationResult`` into a proposal.

    The optimized prompt becomes a deterministic ``prompt_ref``; the complete
    configuration hash is computed by :func:`full_config_from_opik_optimizer`.
    Generation and evaluation costs are injected into disjoint
    ``CostBreakdown`` categories (unknown when not declared); the SDK's own
    usage is left to :func:`opik_optimizer_result_evidence`.
    """

    if generation_cost_micro_usd is not None:
        _validate_cost(generation_cost_micro_usd, "generation_cost_micro_usd")
    if evaluation_cost_micro_usd is not None:
        _validate_cost(evaluation_cost_micro_usd, "evaluation_cost_micro_usd")

    prompt = _single_prompt(getattr(result, "prompt", None))
    messages = _canonical_messages(prompt)
    config_diff: dict[str, Any] = {"prompt_ref": prompt_ref_from_messages(messages)}
    cost_breakdown = CostBreakdown(
        candidate_generation=generation_cost_micro_usd,
        judge=evaluation_cost_micro_usd,
    )
    return CandidateProposal(
        optimizer_source=source,
        parent_hash=parent.hash,
        changed_fields=tuple(config_diff),
        config_diff=config_diff,
        required_capabilities=frozenset(),
        cost_breakdown=cost_breakdown,
    )


def full_config_from_opik_optimizer(
    parent: CandidateVersion, proposal: CandidateProposal
) -> CandidateVersion:
    """Compose the complete candidate config and prove lossless re-import (A04)."""

    version = compose_candidate(parent, proposal)
    reimported = import_candidate_config(
        version.to_payload(), expected_hash=version.hash
    )
    if reimported.hash != version.hash:  # defensive; import_candidate_config checks
        raise ValueError("opik-optimizer full config re-import mismatch")
    return version


def opik_optimizer_result_evidence(result: Any) -> dict[str, Any]:
    """Surface the SDK's reported usage/cost as evidence (never a price claim).

    The figures are reported by the SDK in its own units; they are recorded
    here for the evidence trail and are deliberately NOT folded into the
    platform's micro-USD ``CostBreakdown`` (which uses declared values only).
    """

    def _num(value: Any) -> Any:
        return (
            value
            if isinstance(value, (int, float)) and not isinstance(value, bool)
            else None
        )

    usage = getattr(result, "llm_token_usage_total", None)
    return {
        "optimizer": getattr(result, "optimizer", None),
        "score": _num(getattr(result, "score", None)),
        "llm_calls": _num(getattr(result, "llm_calls", None)),
        "llm_cost_total": _num(getattr(result, "llm_cost_total", None)),
        "llm_token_usage_total": dict(usage) if isinstance(usage, Mapping) else None,
    }


__all__ = [
    "full_config_from_opik_optimizer",
    "opik_optimizer_result_evidence",
    "opik_optimizer_sdk_version",
    "prompt_ref_from_messages",
    "proposal_from_opik_optimizer_result",
]
