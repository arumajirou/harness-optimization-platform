"""Hermes Agent plugin: reduce terminal output before it reaches the model."""

from __future__ import annotations

import sys
from pathlib import Path

# The hermes launcher unsets PYTHONPATH, so find ``src`` from this file's real path.
_SRC = str(Path(__file__).resolve().parents[4])
if _SRC not in sys.path:
    sys.path.append(_SRC)

from optimizer_platform.integrations.context_compression.guard import default_store, reduce_output  # noqa: E402


def _transform(output: str = "", command: str = "", **_: object) -> str | None:
    result = reduce_output(output.encode("utf-8", "surrogateescape"), default_store(), command=command or "")
    # None tells Hermes to keep its own output.
    return result.output.decode("utf-8", "surrogateescape") if result.raw_path else None


def register(ctx) -> None:
    ctx.register_hook("transform_terminal_output", _transform)
