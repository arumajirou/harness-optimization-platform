"""Boundary DTOs and ports for durable study bindings (search resume).

This module stays SDK-free.  The Optuna integration translates a binding
into study open/create calls; persistence implements the binding store.
Ownership is decided by the stored spec digest, never by the study name
alone, and a missing bound study is never recreated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable


class SearchSpecMismatchError(RuntimeError):
    """Raised when the persisted binding no longer matches the search spec."""


class StudyMissingError(RuntimeError):
    """Raised when a bound study disappeared from its storage.

    The replacement study must not be created silently: the search history
    would fork and the settled trials would be lost from the binding.
    """


@dataclass(frozen=True)
class StudyBinding:
    """One experiment-to-study correspondence record (MDD StudyBinding)."""

    binding_id: str
    experiment_id: str
    optimizer_id: str
    storage_ref: str
    study_name: str
    search_digest: str
    sdk_version: str | None
    revision: int
    created_at: str


@runtime_checkable
class StudyBindingStore(Protocol):
    """Persistence port for study bindings; implemented by SqliteStore."""

    def get_study_binding(
        self, experiment_id: str, optimizer_id: str
    ) -> StudyBinding | None: ...

    def bind_study(
        self,
        experiment_id: str,
        optimizer_id: str,
        storage_ref: str,
        study_name: str,
        search_digest: str,
        sdk_version: str | None = None,
    ) -> StudyBinding: ...


@runtime_checkable
class StudyResumer(Protocol):
    """Resume capability exposed separately from the Optimizer ask/tell port."""

    def resume_study(
        self, binding_store: StudyBindingStore, experiment_id: str
    ) -> None: ...
