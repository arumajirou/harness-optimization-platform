"""AS04 bounded execution layer.

Permission refusal happens BEFORE any execution: a tool outside the allowed
set raises ``ExecutionRefused`` and never falls back to host Python or
ctx_execute. Recovery reuses the reasoning module's bounded rules (max five
repairs, identical-failure stop at two). Timeouts kill the whole process
group (``start_new_session`` children) and reap the direct child.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import signal
import subprocess
from collections.abc import Callable

from optimizer_platform.modules.reasoning.recovery import (
    RecoveryAction,
    RecoveryState,
    record_failure,
)

from .models import FailureSignature


class ExecutionRefused(Exception):
    """Tool not in the allowed set; no host fallback is ever attempted."""


CallFn = Callable[[], object]


class BoundedExecution:
    def __init__(self, allowed_tools: set[str] | frozenset[str]):
        self.allowed = frozenset(allowed_tools)
        self._idempotency: dict[str, object] = {}

    def _check(self, tool: str) -> None:
        if tool not in self.allowed:
            raise ExecutionRefused(
                f"tool {tool!r} is not in the allowed set; host fallback refused"
            )

    @staticmethod
    async def _invoke(call: CallFn) -> object:
        result = call()
        if inspect.isawaitable(result):
            return await result
        return result

    async def execute(self, tool: str, args: dict, call: CallFn) -> object:
        self._check(tool)
        return await self._invoke(call)

    async def run_with_recovery(self, tool: str, args: dict, call: CallFn) -> object:
        self._check(tool)
        state = RecoveryState()
        while True:
            try:
                return await self._invoke(call)
            except Exception as exc:
                signature = FailureSignature.of(tool, exc, args).key
                action = record_failure(state, signature)
                if action is not RecoveryAction.RETRY:
                    raise

    async def execute_idempotent(
        self, tool: str, args: dict, call: CallFn, key: str
    ) -> object:
        self._check(tool)
        if key in self._idempotency:
            return self._idempotency[key]
        value = await self._invoke(call)
        self._idempotency[key] = value
        return value

    async def run_with_timeout(
        self,
        tool: str,
        args: dict,
        proc: subprocess.Popen,
        timeout_s: float,
        pgid: int,
    ) -> object:
        self._check(tool)
        try:
            return await asyncio.to_thread(proc.wait, timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()  # reap the direct child; group members are dead
            raise TimeoutError(
                f"tool {tool!r} timed out after {timeout_s}s; process group {pgid} killed"
            )
