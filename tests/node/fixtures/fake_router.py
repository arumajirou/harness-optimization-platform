#!/usr/bin/env python3
"""Fake pinned router for adapter tests: canned decisions plus test hooks.

Accepts the real CLI flags plus test-only flags (--echo-to, --echo-args-to,
--cache-counter, --sleep-ms) that the production CLI never receives.
"""
import argparse
import json
import os
import sys
import time

parser = argparse.ArgumentParser()
parser.add_argument("--stdin", action="store_true")
parser.add_argument("--language-check", action="store_true")
parser.add_argument("--available", default="")
parser.add_argument("--memory-db", default="")
parser.add_argument("--echo-to", default="")
parser.add_argument("--echo-args-to", default="")
parser.add_argument("--cache-counter", default="")
parser.add_argument("--sleep-ms", type=int, default=0)
args, _unknown = parser.parse_known_args()
text = sys.stdin.read()
if args.sleep_ms:
    time.sleep(args.sleep_ms / 1000.0)
if args.echo_to:
    with open(args.echo_to, "a", encoding="utf-8") as fh:
        fh.write(text)
if args.echo_args_to:
    with open(args.echo_args_to, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(sys.argv[1:], ensure_ascii=False))
if args.cache_counter:
    count = 1
    if os.path.exists(args.cache_counter):
        with open(args.cache_counter, encoding="utf-8") as fh:
            count = int(fh.read()) + 1
    with open(args.cache_counter, "w", encoding="utf-8") as fh:
        fh.write(str(count))
budget = 3000
if "説明" in text or "設計" in text:
    budget = 12272
if args.language_check:
    violation = any(marker in text for marker in ("的", "了", "吗", "这", "那", "很", "又"))
    print(
        json.dumps(
            {
                "violation": violation,
                "lang": "zh" if violation else "ja",
                "reason": "test fixture",
            },
            ensure_ascii=False,
        )
    )
    raise SystemExit(0)
print(
    json.dumps(
        {
            "mode": "PYTHON",
            "confidence": 0.5,
            "fallback_used": False,
            "auto_enabled": False,
            "model_assisted": False,
            "budget": budget,
            "required_tools": ["python_reason"],
            "history_applied": False,
        },
        ensure_ascii=False,
    )
)