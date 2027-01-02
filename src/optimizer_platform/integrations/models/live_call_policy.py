"""Validation-only contract for a separately approved live model capability.

This module intentionally has no transport, credential resolver, downloader, or
filesystem side effect.  A valid plan is not authorization to execute a call.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_MUTABLE_REVISIONS = {"latest", "main", "master"}


@dataclass(frozen=True)
class LiveCallPolicy:
    allow_external: bool = False
    allow_model_download: bool = False
    endpoint: str | None = None
    model_ref: str | None = None
    budget_micro_usd: int | None = None
    data_scope: str = "local"
    credential_env: str | None = None
    approval_ref: str | None = None

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> LiveCallPolicy:
        if not isinstance(value, Mapping):
            raise ValueError("live call policy must be a mapping")  # noqa: TRY004
        known = {
            "allow_external",
            "allow_model_download",
            "endpoint",
            "model_ref",
            "budget_micro_usd",
            "data_scope",
            "credential_env",
            "approval_ref",
        }
        unknown = set(value) - known
        if unknown:
            raise ValueError(f"unknown live call policy fields: {sorted(unknown)}")
        return cls(**dict(value))

    @staticmethod
    def _validate_endpoint(endpoint: str | None, allow_external: bool) -> str:
        if not isinstance(endpoint, str) or not endpoint:
            raise ValueError("live opt-in requires an endpoint")
        parsed = urlparse(endpoint)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("live endpoint must be a credential-free HTTPS URL")
        if allow_external and parsed.hostname in _LOOPBACK_HOSTS:
            raise ValueError("external live opt-in requires a non-loopback endpoint")
        return endpoint

    @staticmethod
    def _validate_model_ref(model_ref: str | None) -> str:
        if not isinstance(model_ref, str) or not model_ref or "@" not in model_ref:
            raise ValueError("live opt-in requires a fixed model reference")
        name, revision = model_ref.rsplit("@", 1)
        if (
            not name
            or not revision
            or revision.lower() in _MUTABLE_REVISIONS
            or any(character.isspace() for character in model_ref)
        ):
            raise ValueError("live opt-in requires a fixed model reference")
        return model_ref

    def validate(self) -> dict[str, Any]:
        if not isinstance(self.allow_external, bool) or not isinstance(
            self.allow_model_download, bool
        ):
            raise ValueError("live opt-in flags must be boolean")  # noqa: TRY004
        if not self.allow_external and not self.allow_model_download:
            if (
                self.endpoint is not None
                or self.model_ref is not None
                or self.budget_micro_usd is not None
                or self.credential_env is not None
                or self.approval_ref is not None
                or self.data_scope != "local"
            ):
                raise ValueError("live settings require explicit opt-in flags")
            return {
                "state": "disabled",
                "execution_allowed": False,
                "live_call": "DISABLED",
                "model_download": "DISABLED",
            }

        endpoint = self._validate_endpoint(self.endpoint, self.allow_external)
        model_ref = self._validate_model_ref(self.model_ref)
        if (
            isinstance(self.budget_micro_usd, bool)
            or not isinstance(self.budget_micro_usd, int)
            or self.budget_micro_usd <= 0
        ):
            raise ValueError("live opt-in requires a positive budget_micro_usd")
        if self.data_scope != "approved":
            raise ValueError("live opt-in requires an approved data scope")
        if not isinstance(self.approval_ref, str) or not self.approval_ref:
            raise ValueError("live opt-in requires an approval_ref")
        if self.allow_external and not self.credential_env:
            raise ValueError(
                "external live opt-in requires a credential environment name"
            )
        if self.credential_env is not None and not _ENV_NAME.fullmatch(
            self.credential_env
        ):
            raise ValueError("credential_env must be an environment variable name")
        return {
            "state": "contract_only",
            "execution_allowed": False,
            "live_call": "NOT_RUN" if self.allow_external else "DISABLED",
            "model_download": "NOT_RUN" if self.allow_model_download else "DISABLED",
            "endpoint": endpoint,
            "model_ref": model_ref,
            "budget_micro_usd": self.budget_micro_usd,
            "data_scope": self.data_scope,
            "credential_env": self.credential_env,
            "approval_ref": self.approval_ref,
        }
