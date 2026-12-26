"""Task catalog context: snapshots and split visibility rules."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TaskSnapshot:
    task_id: str
    revision: str
    split: str  # "train" | "validation" | "test"
    input_ref: str
    verifier_ref: str
    environment_digest: str


def visible_to_optimizer(snapshot: TaskSnapshot) -> bool:
    """Hidden/test splits are never exposed to the optimizer."""
    return snapshot.split != "test"