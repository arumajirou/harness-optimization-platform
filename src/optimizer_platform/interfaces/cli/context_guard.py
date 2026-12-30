"""Filter tool output from stdin to stdout for harness plugins."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from optimizer_platform.integrations.context_compression.guard import (
    default_store,
    reduce_output,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="context-guard")
    parser.add_argument("--store", type=Path, help="directory for saved originals")
    parser.add_argument(
        "--command", default="", help="shell command that produced the output"
    )
    args = parser.parse_args(argv)
    raw = sys.stdin.buffer.read()
    sys.stdout.buffer.write(
        reduce_output(raw, args.store or default_store(), command=args.command).output
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
