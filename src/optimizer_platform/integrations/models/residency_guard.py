"""Production request-path integration for the P0 model-residency controls.

Issue #60: a library-only :mod:`model_residency` is not production
integration. This module adapts the controller to the repository's documented
``ModelBackend`` port (``contracts.ports``) so every ``generate`` call travels
through residency control without coupling domain logic to llama-swap or any
router SDK/HTTP internals.

The wrapper is transport-agnostic: it wraps any injected ``ModelBackend``
(including ``FakeModelBackend`` in CPU-only tests) and delegates the actual
call only after affinity, alias-fingerprint, attribution, circuit-breaker and
GPU-lease checks have passed. Unauthorized requests are rejected with an
explicit reason and never remapped to a different model.
"""

from __future__ import annotations

from collections.abc import Callable

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.ports import ModelBackend, ModelResponse
from optimizer_platform.integrations.models.openai_compatible import ModelBackendError
from optimizer_platform.modules.operations.model_residency import (
    AliasMismatch,
    CancellationToken,
    CircuitOpen,
    DrainTimeout,
    LeaseWaitTimeout,
    RequestCancelled,
    ResidencyController,
    UnauthorizedTransition,
)


class ResidencyGuardedModelBackend:
    """Wrap a :class:`ModelBackend` with fail-closed residency control."""

    def __init__(
        self,
        backend: ModelBackend,
        controller: ResidencyController,
        *,
        workload_resolver: Callable[[str], str] | None = None,
        session_resolver: Callable[[str], str] | None = None,
        request_id_factory: Callable[[], str] | None = None,
        vram_mib: int = 0,
    ) -> None:
        self._backend = backend
        self._controller = controller
        self._workload = workload_resolver or (lambda _model: "default")
        self._session = session_resolver or (lambda _model: "default-session")
        self._request_counter = 0
        self._request_id_factory = request_id_factory
        self._vram_mib = vram_mib

    def capabilities(self) -> AdapterCapabilities:
        return self._backend.capabilities()

    def _next_request_id(self, model_ref: str) -> str:
        if self._request_id_factory is not None:
            return self._request_id_factory()
        self._request_counter += 1
        return f"residency-{self._request_counter}-{model_ref}"

    def generate(
        self,
        prompt: str,
        model_ref: str,
        *,
        token: CancellationToken | None = None,
    ) -> ModelResponse:
        controller = self._controller
        request_id = self._next_request_id(model_ref)
        workload = self._workload(model_ref)

        def _call() -> ModelResponse:
            return self._backend.generate(prompt, model_ref)

        try:
            return controller.dispatch(
                request_id=request_id,
                session_id=self._session(model_ref),
                workload=workload,
                model=model_ref,
                execute=_call,
                token=token,
                vram_mib=self._vram_mib,
            )
        except UnauthorizedTransition as exc:
            raise ModelBackendError(f"unauthorized model transition rejected: {exc}") from exc
        except AliasMismatch as exc:
            raise ModelBackendError(f"alias fingerprint mismatch rejected: {exc}") from exc
        except (CircuitOpen, LeaseWaitTimeout, DrainTimeout, RequestCancelled) as exc:
            raise ModelBackendError(f"residency control rejected request: {exc}") from exc