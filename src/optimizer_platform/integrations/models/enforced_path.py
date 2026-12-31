"""Single enforced request path for authorized clients (Issue #60 item G).

Hermes, OpenCode, Kanban tasks and any other authorized client must reach
local models through :class:`EnforcedModelPath` — the one entry point that
combines the residency controller, the exclusive GPU lease and verified
attribution. Documenting a bypass does not eliminate it: this module gives
clients a drop-in guarded surface so direct backend-port calls become an
unnecessary detour rather than the default.

Router-level enforcement (llama-swap side, out of this repository) remains
the deployment-gate item for closing the bypass for clients that can only
be pointed at raw URLs.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from optimizer_platform.integrations.models.residency_guard import (
    ModelBackend,
    ModelResponse,
    ResidencyGuardedModelBackend,
)
from optimizer_platform.modules.operations.model_residency import (
    CancellationToken,
    ResidencyController,
)


@dataclass(frozen=True)
class ClientIdentity:
    """Genuine production identity injected by the calling client.

    ``verified`` is derived, never caller-asserted: the sentinel values are
    never accepted as verified production identity (item E).
    """

    client: str  # "hermes" | "opencode" | "kanban" | ...
    session_id: str
    workload: str

    @property
    def verified(self) -> bool:
        return bool(self.client) and self.session_id != "unattributed" and self.workload != "unattributed"


class EnforcedModelPath:
    """The common enforced request path; rejects unverified identities in strict mode."""

    def __init__(
        self,
        backend: ModelBackend,
        controller: ResidencyController,
        *,
        identity_resolver: Callable[[str], ClientIdentity] | None = None,
        strict: bool = True,
    ) -> None:
        self._guarded = ResidencyGuardedModelBackend(
            backend,
            controller,
            workload_resolver=lambda model: self._identity(model).workload,
            session_resolver=lambda model: self._identity(model).session_id,
        )
        self._identity_resolver = identity_resolver or (lambda _model: ClientIdentity("", "unattributed", "unattributed"))
        self._strict = strict

    def generate(
        self,
        prompt: str,
        model_ref: str,
        *,
        token: CancellationToken | None = None,
    ) -> ModelResponse:
        identity = self._identity(model_ref)
        if self._strict and not identity.verified:
            raise PermissionError(
                f"unverified client identity for {model_ref}: strict enforced path requires "
                "genuine session/workload identity (item E/G)"
            )
        return self._guarded.generate(prompt, model_ref, token=token)

    def _identity(self, model: str) -> ClientIdentity:
        return self._identity_resolver(model)