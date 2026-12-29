"""CLI: print the deterministic reasoning route for one task text as JSON.

Fail-closed: tools count as unavailable unless passed via --available, so a
bare call degrades to NATIVE_DEEP. The router never enables execution
(auto_enabled=false); the adapter plugin persists the decision only, and the
live thinking-depth plugin remains the single effective budget controller.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from optimizer_platform.modules.reasoning.language_guard import check_language
from optimizer_platform.modules.reasoning.memory import RoutingMemory
from optimizer_platform.modules.reasoning.router import RoutingContext, route
from optimizer_platform.modules.reasoning.tools import ToolAvailability

_TOOL_NAMES = ("python_reason", "shell", "mcp", "memory")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reasoning-router")
    parser.add_argument("--text", default=None)
    parser.add_argument("--stdin", action="store_true")
    parser.add_argument("--language-check", action="store_true")
    parser.add_argument(
        "--available", default="", help="comma-separated available tools"
    )
    parser.add_argument("--token-budget", type=int, default=None)
    parser.add_argument("--time-budget-s", type=float, default=None)
    parser.add_argument("--memory-db", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.text is not None:
        text = args.text
    elif args.stdin:
        text = sys.stdin.read()
    else:
        text = ""
    if args.language_check:
        result = check_language(text)
        print(
            json.dumps(
                {
                    "violation": result.violation,
                    "lang": result.lang,
                    "reason": result.reason,
                },
                ensure_ascii=False,
            )
        )
        return 0
    available = {name.strip() for name in args.available.split(",") if name.strip()}
    availability = ToolAvailability(**{name: name in available for name in _TOOL_NAMES})
    memory = (
        RoutingMemory(db_path=args.memory_db) if args.memory_db is not None else None
    )
    decision = route(
        text,
        RoutingContext(
            availability=availability,
            token_budget=args.token_budget,
            time_budget_s=args.time_budget_s,
            memory=memory,
        ),
    )
    print(
        json.dumps(
            {
                "mode": decision.mode.value,
                "confidence": decision.confidence,
                "fallback_used": decision.fallback_used,
                "auto_enabled": decision.auto_enabled,
                "model_assisted": decision.model_assisted,
                "budget": decision.budget,
                "required_tools": list(decision.required_tools),
                "history_applied": decision.history_applied,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
