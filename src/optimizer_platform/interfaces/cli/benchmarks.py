"""CLI for native benchmark preparation, plans, execution and evidence."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from optimizer_platform.integrations.benchmarks.catalog import BENCHMARKS
from optimizer_platform.integrations.benchmarks.plans import build_plan
from optimizer_platform.integrations.benchmarks.preparation import acquire_data, prepare
from optimizer_platform.modules.benchmarks.application import (
    import_results,
    load_config,
    run_benchmark,
)


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser(
        "benchmark", help="native benchmark suites and per-task evidence"
    )
    sub = parser.add_subparsers(dest="benchmark_command", required=True)
    sub.add_parser("list", help="list implemented suites and pinned upstream recipes")
    doctor = sub.add_parser(
        "doctor", help="inspect installed tools and prepared datasets"
    )
    doctor.add_argument(
        "--runtime-root", type=Path, default=Path("var/benchmarks/runtime")
    )
    prep = sub.add_parser(
        "prepare", help="install isolated dependencies and pinned upstream sources"
    )
    prep.add_argument("--suite", choices=["all", *BENCHMARKS], default="all")
    prep.add_argument(
        "--runtime-root", type=Path, default=Path("var/benchmarks/runtime")
    )
    prep.add_argument(
        "--data",
        action="store_true",
        help="also export bounded official dataset subsets",
    )
    prep.add_argument("--limit", type=int, default=16)
    for name in ("plan", "run", "import-results"):
        item = sub.add_parser(name)
        item.add_argument("--config", type=Path, required=True)
        if name == "import-results":
            item.add_argument("--results", type=Path, required=True)
    status = sub.add_parser("status")
    status.add_argument("--run-dir", type=Path, required=True)


def doctor(root: Path) -> dict:
    manifest = root / "runtime-manifest.json"
    data = json.loads(manifest.read_text()) if manifest.exists() else {"suites": {}}
    tools = {
        name: shutil.which(name)
        for name in ("uv", "docker", "harbor", "opencode", "lm_eval")
    }
    suites = {}
    for suite, definition in BENCHMARKS.items():
        entry = dict(data.get("suites", {}).get(suite, {}))
        dataset = root / "datasets" / suite / "manifest.json"
        entry.update(
            implementation="AVAILABLE",
            engine=definition.engine,
            dataset="PREPARED"
            if dataset.exists()
            else "EXPLICIT_TASK_SELECTION"
            if definition.engine in {"harbor", "pytest", "bfcl", "lm_eval"}
            else "NOT_PREPARED",
            live_evaluation=entry.get("live_evaluation", "NOT_RUN"),
        )
        if dataset.exists():
            entry["dataset_manifest"] = json.loads(dataset.read_text())
        python = entry.get("native_python")
        entry["interpreter_available"] = bool(python and Path(python).is_file())
        suites[suite] = entry
    return {"schema_version": 1, "tools": tools, "suites": suites}


def handle(args) -> tuple[int, dict | list]:
    try:
        command = args.benchmark_command
        if command == "list":
            return 0, [item.to_payload() for item in BENCHMARKS.values()]
        if command == "doctor":
            return 0, doctor(args.runtime_root.expanduser().resolve())
        if command == "prepare":
            suites = list(BENCHMARKS) if args.suite == "all" else [args.suite]
            manifest = prepare(args.runtime_root, suites)
            if args.data:
                results = {}
                for suite in suites:
                    if suite in {
                        "evalplus-humaneval",
                        "evalplus-mbpp",
                        "swe-bench-verified",
                        "swe-bench-lite",
                        "longbench",
                        "longmemeval",
                        "livecodebench",
                    }:
                        try:
                            results[suite] = acquire_data(
                                args.runtime_root, suite, limit=args.limit
                            )
                        except Exception as exc:
                            results[suite] = {"status": "ERROR", "error": str(exc)}
                manifest["dataset_preparation"] = results
            failed = any(
                row.get("status") == "ERROR"
                for row in manifest.get("dataset_preparation", {}).values()
            )
            return (1 if failed else 0), manifest
        if command == "status":
            root = args.run_dir
            return 0, {
                name: json.loads((root / name).read_text())
                for name in (
                    "process-state.json",
                    "report.json",
                    "imported-result.json",
                    "native-error.json",
                )
                if (root / name).exists()
            }
        config = load_config(args.config)
        if command == "plan":
            return 0, build_plan(config).to_payload()
        if command == "import-results":
            result = import_results(config, args.results)
        else:
            result = run_benchmark(config)
        return (0 if result.status == "COMPLETED" else 1), result.to_payload()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return 2, {"error": type(exc).__name__, "message": str(exc)}
