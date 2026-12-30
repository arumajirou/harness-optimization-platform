"""Isolated Vision configuration candidates for the Basalt gateway.

Candidates are derived copies of the production config: every baseline
engine setting and the LoRA adapter survive unless a delta declares the
change.  The status is always METADATA_ONLY — static inspection of model
capabilities or config schemas is never live inference evidence, and no
candidate here claims otherwise.

Mode names mirror the installed release v0.12.0
(``serve/engine/vision_env.py``: VISION_MODES = off/dynamic/cpu, or a GPU
number); the schema evidence is
``docs/configuration/basalt_config.schema.json`` of the same release.
"""
from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass

STATUS_METADATA_ONLY = "METADATA_ONLY"

VISION_MODES = ("off", "dynamic", "cpu")  # mirror: release v0.12.0 vision_env.py
CONTEXTS = (131072, 196608, 262144, 524288)
_SUFFIX = {131072: "128k", 196608: "192k", 262144: "256k", 524288: "512k"}


@dataclass(frozen=True)
class Candidate:
    name: str
    config: dict
    deltas: tuple[str, ...]
    notes: tuple[str, ...] = ()
    status: str = STATUS_METADATA_ONLY
    evidence: tuple[str, ...] = ()


def _set(config: dict, path: str, value: object) -> None:
    """Set ``models[0].vision``-style paths; only the paths used here exist."""
    head, _, tail = path.partition(".")
    if head == "models[0]":
        config["models"][0][tail] = value
    elif head == "engine":
        config["engine"][tail] = value
    else:
        raise ValueError(f"unsupported candidate path: {path!r}")


def _valid_vision(value: object) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip().lower()
    return text in VISION_MODES or (text.isascii() and text.isdigit())


def build_candidates(
    baseline: dict,
    *,
    baseline_sha256: str,
    vision_exe_exists: Callable[[str], bool],
    release_root: str,
) -> list[Candidate]:
    """Derive the candidate set from the production baseline, never mutating it."""
    evidence = (
        f"baseline sha256:{baseline_sha256}",
        "installed release v0.12.0 schema + help (basalt_config.schema.json, vision_env.py)",
        "MODEL_CAPABILITIES.json status METADATA_CHECKED (not live inference)",
    )

    def derive(name: str, deltas: dict[str, object], notes: tuple[str, ...] = ()) -> Candidate:
        config = copy.deepcopy(baseline)
        for path, value in deltas.items():
            _set(config, path, value)
        return Candidate(name=name, config=config, deltas=tuple(deltas),
                         notes=notes, evidence=evidence)

    out: list[Candidate] = [
        Candidate(name="text-baseline-512k", config=copy.deepcopy(baseline),
                  deltas=(), evidence=evidence,
                  notes=("text-only performance regression reference",)),
    ]
    for ctx in CONTEXTS:
        deltas: dict[str, object] = {"models[0].vision": "dynamic"}
        if ctx != baseline["engine"]["max-context"]:
            deltas["engine.max-context"] = ctx
        out.append(derive(f"vision-dynamic-{_SUFFIX[ctx]}", deltas,
                          notes=("in-process mmproj encoding; ENC/ENCV borrow expert-cache slots",)))
    out.append(derive("vision-cpu-512k", {"models[0].vision": "cpu"},
                      notes=("cpu sidecar is slow per installed release help",)))
    out.append(derive("vision-sidecar-gpu0-512k", {"models[0].vision": "0"},
                      notes=("sidecar shares a slice of the expert cache on card 0; "
                             "VRAM contention with the baseline is expected",)))
    vision_exe = f"{release_root}/bin/basalt-vision"
    if vision_exe_exists(vision_exe):
        out.append(derive("vision-external-512k",
                          {"engine.vision-external": True,
                           "models[0].vision-exe": vision_exe},
                          notes=("embeddings come from basalt-vision (GENI requests)",)))
    out.append(derive("vision-elastic-512k", {"engine.vram-elastic": True},
                      notes=("schema says vram-elastic is Flash-Next only; "
                             "verify runtime support before use",)))
    out.append(derive("vision-cache-512k",
                      {"models[0].vision": "dynamic",
                       "models[0].vision-cache-mib": 512},
                      notes=("server-side image/video embedding cache; raise above the "
                             "combined embedding size to reuse long contexts",)))
    return out


def validate_candidate(config: dict, *, baseline: dict,
                       declared: set[str]) -> list[str]:
    """Problems with a candidate config: undeclared drift or invalid vision value."""
    problems: list[str] = []
    for key, value in baseline.get("engine", {}).items():
        if f"engine.{key}" in declared:
            continue
        if config.get("engine", {}).get(key) != value:
            problems.append(f"engine.{key} drifted from baseline")
    for key in config.get("engine", {}):
        if key not in baseline.get("engine", {}) and f"engine.{key}" not in declared:
            problems.append(f"engine.{key} is not in the baseline and not declared")
    ctx = config.get("engine", {}).get("max-context")
    if ctx is not None and ctx not in CONTEXTS:
        problems.append(f"engine.max-context {ctx} is outside the tested ladder")
    base_model = (baseline.get("models") or [{}])[0]
    cand_model = (config.get("models") or [{}])[0]
    for key in ("model", "adapter"):
        if cand_model.get(key) != base_model.get(key):
            problems.append(f"models[0].{key} drifted from baseline")
    vision = cand_model.get("vision")
    if vision is not None and not _valid_vision(vision):
        problems.append(f"models[0].vision {vision!r} is not a valid mode "
                        f"(expected one of {VISION_MODES} or a GPU number)")
    return problems