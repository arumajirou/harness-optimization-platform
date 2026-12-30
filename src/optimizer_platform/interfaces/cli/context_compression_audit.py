"""Thin CLI for the isolated context-compression audit harness."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from optimizer_platform.integrations.context_compression.audit import (
    CommandCompressionAdapter,
    build_report,
    not_run_candidate,
    run_candidate_audit,
    write_report,
)
from optimizer_platform.integrations.context_compression.fake import (
    FAKE_BASELINE,
    FAKE_CANDIDATE,
    FakeCompressionAdapter,
    fake_candidate_spec,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="context-compression-audit")
    parser.add_argument("--run-id", required=True, help="evidence run identifier")
    parser.add_argument("--output", required=True, type=Path, help="JSON report path")
    parser.add_argument("--mode", choices=("fake", "catalog"), default="fake")
    parser.add_argument(
        "--execute",
        action="store_true",
        help="execute only candidates explicitly marked executable and local-only",
    )
    return parser


def _catalog_entries(
    execute: bool, run_dir: Path, baseline: bytes
) -> list[dict[str, object]]:
    # Imported lazily so the fake E2E has no dependency on candidate manifests.
    from optimizer_platform.integrations.context_compression.registry import (
        candidate_specs,
        local_executable_specs,
    )

    entries: list[dict[str, object]] = []
    for spec in (*candidate_specs(), *local_executable_specs()):
        if not execute:
            if spec.executable and spec.status == "NOT_RUN":
                spec = replace(
                    spec, reason="execution requires the explicit --execute flag"
                )
            entries.append(not_run_candidate(spec))
            continue
        if not spec.executable:
            entries.append(not_run_candidate(spec))
            continue
        if spec.requires_network or spec.requires_secrets:
            entries.append(
                not_run_candidate(
                    replace(
                        spec,
                        status="INCONCLUSIVE",
                        reason="network/secret execution is disabled",
                    )
                )
            )
            continue
        if spec.command and shutil.which(spec.command[0]) is None:
            entries.append(
                not_run_candidate(
                    replace(
                        spec,
                        status="INCONCLUSIVE",
                        reason="command not found on PATH",
                    )
                )
            )
            continue
        entries.append(
            run_candidate_audit(
                spec=spec,
                baseline=baseline,
                adapter=CommandCompressionAdapter(spec),
                run_dir=run_dir,
            )
        )
    return entries


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", args.run_id)
        or ".." in args.run_id
    ):
        print(json.dumps({"error": "invalid run_id"}))
        return 2
    try:
        if args.mode == "fake":
            spec = fake_candidate_spec()
            entry = run_candidate_audit(
                spec=spec,
                baseline=FAKE_BASELINE,
                adapter=FakeCompressionAdapter(
                    output=FAKE_CANDIDATE, recovered=FAKE_BASELINE
                ),
                run_dir=args.output.parent,
            )
            candidates = [entry]
        else:
            # The catalog fixture is deliberately the same bytes for every
            # candidate; candidates that are not executable remain NOT_RUN.
            from optimizer_platform.integrations.context_compression.fake import (
                FAKE_BASELINE as catalog_baseline,
            )

            candidates = _catalog_entries(
                args.execute, args.output.parent, catalog_baseline
            )
        report = build_report(args.run_id, candidates, args.mode)
        write_report(report, args.output)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        summary = cast(dict[str, Any], report["summary"])
        return 0 if summary.get("PASS", 0) > 0 and summary.get("FAIL", 0) == 0 else 1
    except Exception as exc:  # noqa: BLE001
        # Do not include exception text: subprocess arguments can contain secrets.
        print(json.dumps({"error": type(exc).__name__}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
