"""GPU ownership verdict for the unified local model gateway.

Pure policy: given observed facts (campaign state, loaded models, lease
holder, other GPU processes), decide whether this gateway may run inference.
One 16 GB card means exactly one inference workload; anything unexplained
makes the GPU not-free rather than assuming it is ours.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class GpuVerdict:
    free: bool
    campaign_active: bool
    loaded_models: tuple[str, ...]
    lease_held_by: str | None
    contention: tuple[str, ...]
    reason: str


def gpu_verdict(
    *,
    campaign_active: bool,
    loaded_models: list[str] | tuple[str, ...],
    lease_held_by: str | None,
    other_gpu_processes: list[dict] | tuple[dict, ...],
    external_client_loaded: str | None,
) -> GpuVerdict:
    loaded = tuple(loaded_models)
    processes = tuple(other_gpu_processes)
    contention: list[str] = []
    if len(loaded) > 1:
        contention.append(f"multiple models loaded at once: {', '.join(loaded)}")
    if len(processes) > 1:
        contention.append(f"{len(processes)} GPU processes observed")
    if len(processes) > 0 and loaded and len(processes) != len(loaded):
        contention.append("engine count differs from loaded model count")

    if campaign_active:
        return GpuVerdict(False, True, loaded, lease_held_by, tuple(contention),
                          "benchmark campaign is active; GPU belongs to the campaign")
    if contention:
        return GpuVerdict(False, False, loaded, lease_held_by, tuple(contention),
                          "GPU contention: " + "; ".join(contention))
    if external_client_loaded:
        return GpuVerdict(False, False, loaded, lease_held_by, (),
                          f"external client owns the GPU (loaded model {external_client_loaded!r})")
    if processes:
        pid = processes[0].get("pid")
        return GpuVerdict(False, False, loaded, lease_held_by, (),
                          f"unowned GPU process {pid} must be identified before inference")
    return GpuVerdict(True, False, loaded, lease_held_by, (),
                      "no competing GPU workload; exclusive slot available")