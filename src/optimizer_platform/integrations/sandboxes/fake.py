"""Deterministic scripted Sandbox implementation for contract tests."""

from __future__ import annotations

from collections.abc import Sequence

from optimizer_platform.contracts.capabilities import AdapterCapabilities
from optimizer_platform.contracts.sandbox import SandboxRequest, SandboxResult


class FakeSandbox:
    def __init__(self, results: Sequence[SandboxResult] = ()) -> None:
        self._results = list(results)
        self._requests: list[SandboxRequest] = []
        if any(not isinstance(result, SandboxResult) for result in self._results):
            raise TypeError("results must contain SandboxResult values")

    @property
    def requests(self) -> tuple[SandboxRequest, ...]:
        return tuple(self._requests)

    def capabilities(self) -> AdapterCapabilities:
        return AdapterCapabilities()

    def run(self, request: SandboxRequest) -> SandboxResult:
        self._requests.append(request)
        if not self._results:
            raise RuntimeError("fake sandbox has no scripted result")
        return self._results.pop(0)
