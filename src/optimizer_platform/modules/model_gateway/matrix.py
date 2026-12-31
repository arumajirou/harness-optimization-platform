"""Acceptance matrix for the unified local model gateway (mission §14).

Rows are the six logical model targets (Swift base/LoRA, Muse base/adapter,
Nano base/adapter); columns are per-application discovery/inference plus the
cross-cutting capability columns.  Classification is evidence-based:
static registration alone yields at most PARTIALLY_VERIFIED, live cells stay
BLOCKED until a recorded live result raises them, and unsupported
combinations are NOT_APPLICABLE — never PASS.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from optimizer_platform.modules.model_gateway.domain import ModelEntry

_APPS = ("opencode", "dsh", "hermes")
_TARGETS = ("swift-base", "swift-lora", "muse-base", "muse-adapter", "nano-base", "nano-adapter")
_LIVE_COLUMNS = ("inference", "tool_calling", "streaming", "runtime_identity", "adapter_applied")

_SWIFT_BASE = re.compile(r"^(swift-(qwen4|seppia)|qwen4-35b-a3b-nvfp4-basalt-|swift-basalt-v012-plain)")
_SWIFT_LORA_MARKERS = ("lora-opt", "thinkingcap", "-selected-", "-all-adapters")
_MUSE_ADAPTER_MARKERS = ("-selected-", "-all-adapters")


def target_of(model_id: str) -> str | None:
    """Logical target family for a catalog model id, or None when unrelated."""
    if model_id.startswith("nemo-"):
        return "nano-base"
    if model_id.startswith("muse-"):
        if "-selected-" in model_id or "-all-adapters" in model_id:
            return "muse-adapter"
        return "muse-base"
    swift_lora_marker = any(m in model_id for m in _SWIFT_LORA_MARKERS)
    if swift_lora_marker or model_id.startswith("swift-"):
        # a swift-family id with a LoRA/adapter marker is an adapter build even
        # when the base-family regex also matches (e.g. swift-qwen4-...-lora-opt)
        if _SWIFT_BASE.match(model_id) and not swift_lora_marker:
            return "swift-base"
        return "swift-lora"
    if _SWIFT_BASE.match(model_id):
        return "swift-base"
    return None


def build_matrix(
    *,
    catalog: Sequence[ModelEntry],
    apps: Mapping[str, Sequence[ModelEntry]],
    live_results: Mapping[tuple[str, str, str], Mapping[str, Any]],
) -> dict[str, Any]:
    """Build the machine-readable acceptance matrix.

    ``live_results`` keys are ``(app, target, column)``; a recorded result
    ``{"status": ..., "evidence": ...}`` replaces the default BLOCKED cell.
    """
    catalog_ids = {e.model_id for e in catalog}
    app_ids = {name: {e.model_id for e in entries} for name, entries in apps.items()}
    ctx_by_app: dict[str, dict[str, int]] = {}
    for name, entries in apps.items():
        ctx_by_app[name] = {e.model_id: e.context_length for e in entries if e.context_length}
    tool_by_id: dict[str, bool | None] = {e.model_id: e.tool_call_support for e in catalog}

    rows: list[dict[str, Any]] = []
    for target in _TARGETS:
        models = sorted(mid for mid in catalog_ids if target_of(mid) == target)
        cells: dict[str, dict[str, Any]] = {}
        for app in _APPS:
            for column in ("discovery", "inference"):
                cells[f"{app}_{column}"] = _cell(
                    app, target, column, models, app_ids[app], live_results)
        cells["tool_calling"] = _capability_cell(
            models, tool_by_id, all_models_have_tool=True,
            live=live_results.get(("any", target, "tool_calling")))
        cells["streaming"] = _capability_cell(
            models, {}, all_models_have_tool=None,
            live=live_results.get(("any", target, "streaming")))
        cells["context_config"] = _context_cell(target, models, ctx_by_app, app_ids)
        cells["runtime_identity"] = _blocked_or_live(
            live_results.get(("any", target, "runtime_identity")),
            "runtime identity requires a live generation check")
        cells["adapter_applied"] = _adapter_cell(target, models, live_results)
        rows.append({
            "target": target,
            "models": models,
            "cells": cells,
        })
    return {
        "schema_version": 1,
        "targets": list(_TARGETS),
        "columns": sorted(cells_keys(rows)),
        "rows": rows,
        "policy": "static registration never yields VERIFIED; unsupported combos are NOT_APPLICABLE",
    }


def cells_keys(rows: list[dict[str, Any]]) -> set[str]:
    keys: set[str] = set()
    for row in rows:
        keys.update(row["cells"].keys())
    return keys


def _blocked_or_live(live: Mapping[str, Any] | None, detail: str) -> dict[str, Any]:
    if live and live.get("status"):
        return {"status": live["status"], "detail": live.get("evidence", detail)}
    return {"status": "BLOCKED", "detail": detail}


def _cell(app: str, target: str, column: str, models: Sequence[str],
          app_ids: set[str], live_results: Mapping[tuple[str, str, str], Mapping[str, Any]]) -> dict[str, Any]:
    if column == "inference":
        return _blocked_or_live(live_results.get((app, target, "inference")),
                                "live inference not run (GPU exclusivity window required)")
    if not models:
        return {"status": "NOT_APPLICABLE", "detail": "no catalog model for this target"}
    exposed = [m for m in models if m in app_ids]
    if len(exposed) == len(models):
        return {"status": "PARTIALLY_VERIFIED",
                "detail": f"registered in {app} ({len(exposed)} models); live discovery pending"}
    if exposed:
        return {"status": "PARTIALLY_VERIFIED",
                "detail": f"partially registered in {app}: missing {sorted(set(models) - set(exposed))}"}
    return {"status": "BLOCKED", "detail": f"not registered in {app}; sync required"}


def _capability_cell(models: Sequence[str], tool_by_id: Mapping[str, bool | None],
                     *, all_models_have_tool: bool | None,
                     live: Mapping[str, Any] | None) -> dict[str, Any]:
    if not models:
        return {"status": "NOT_APPLICABLE", "detail": "no catalog model for this target"}
    if all_models_have_tool is True and not all(tool_by_id.get(m, False) for m in models):
        return {"status": "NOT_APPLICABLE", "detail": "tool calling not supported by target models"}
    if live and live.get("status"):
        return {"status": live["status"], "detail": live.get("evidence", "")}
    return {"status": "BLOCKED", "detail": "live capability check not run"}


def _context_cell(target: str, models: Sequence[str], ctx_by_app: Mapping[str, Mapping[str, int]],
                  app_ids: Mapping[str, set[str]]) -> dict[str, Any]:
    if not models:
        return {"status": "NOT_APPLICABLE", "detail": "no catalog model for this target"}
    per_model: dict[str, dict[str, int]] = {}
    for app, mapping in ctx_by_app.items():
        for model_id in models:
            if model_id in mapping and model_id in app_ids.get(app, set()):
                per_model.setdefault(model_id, {})[app] = mapping[model_id]
    compared = {mid: values for mid, values in per_model.items() if len(values) >= 2}
    if not compared:
        return {"status": "BLOCKED", "detail": "no model of this target is declared by two apps yet"}
    bad = {mid: values for mid, values in compared.items() if len(set(values.values())) > 1}
    if bad:
        return {"status": "BLOCKED", "detail": f"context differs across apps for {sorted(bad)}"}
    return {"status": "PARTIALLY_VERIFIED",
            "detail": f"per-model context consistent across apps for {len(compared)} models; live long-context pending"}


def _adapter_cell(target: str, models: Sequence[str],
                  live_results: Mapping[tuple[str, str, str], Mapping[str, Any]]) -> dict[str, Any]:
    if target in ("swift-base", "muse-base", "nano-base"):
        return {"status": "NOT_APPLICABLE", "detail": "base target: adapter application not applicable"}
    if not models:
        return {"status": "NOT_APPLICABLE", "detail": "no catalog model for this target"}
    return _blocked_or_live(live_results.get(("any", target, "adapter_applied")),
                             "adapter weight application needs runtime evidence (tensor identity / controlled comparison)")