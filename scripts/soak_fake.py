#!/usr/bin/env python3
"""P12 offline fake soak — fixed-load fake-task soak against a temporary DB.

The acceptance criteria were fixed BEFORE this harness runs; they are recorded
verbatim in ``var/runs/full-completion-20261227/RUN_LOG.md`` (Task 12 section,
「基準事前固定」) and must not be weakened afterwards:

1. ``task_count`` fake tasks (default 100) — fake backend only, no network,
   no live calls.
2. Every trial of the soak experiment terminal
   (SUCCEEDED/FAILED/TIMED_OUT/CANCELLED, the same terminal set the runner
   uses in ``experiment_runner.py``).
3. Zero duplicate dispatch: re-running the experiment must not dispatch
   again (trial count, budget settlement and ``trial_finished`` events
   unchanged; re-run resumes).
4. Budget within limits (``settled_total <= budget_limit`` for both
   experiments).
5. Unknown cost stays INCONCLUSIVE and is never promoted (a second
   experiment created with ``--cost-unknown``).
6. One healthy rollback cycle: seed baseline -> main PASS promotes the
   candidate -> ``store.rollback()`` restores the baseline.

Task representation (controller Ruling 21, Option A): the CLI evaluation
path.  ``experiment create --sample-count N`` yields N paired fake task
outcomes; ``experiment run`` uses the literal fake backend (FakeRunner built
from ``paired_outcomes``); ``experiment status`` reports trials + budget.
Only existing CLI/Store APIs are used — no new store features.

Formal run:  PYTHONPATH=src python3 scripts/soak_fake.py           (100 tasks)
Dev smoke:   PYTHONPATH=src python3 scripts/soak_fake.py --task-count 20

Exit 0 when every criterion holds, 1 otherwise (criteria miss is reported as
a violation, never silenced).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore
from optimizer_platform.interfaces.cli.main import main as cli_main

TERMINAL_STATUSES = {"SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED"}
MAIN_ID = "soak-main"
UNKNOWN_ID = "soak-unknown"
BUDGET_LIMIT = 10_000_000
FORMAL_TASK_COUNT = 100
SMOKE_TASK_COUNT = 20


def _cli(db: Path, *argv: str) -> tuple[int, dict[str, Any]]:
    """Run one CLI lifecycle command; capture its JSON payload and exit code."""

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cli_main(["--db", str(db), *argv])
    text = buffer.getvalue().strip()
    return code, (json.loads(text) if text else {})


def _create_args(experiment_id: str, task_count: int, extra: list[str]) -> list[str]:
    return [
        "experiment",
        "create",
        "--id",
        experiment_id,
        "--sample-count",
        str(task_count),
        "--baseline-quality",
        "0.9",
        "--candidate-quality",
        "1.0",
        "--floor",
        "0.8",
        "--min-samples",
        "5",
        "--budget",
        str(BUDGET_LIMIT),
        *extra,
    ]


def soak(task_count: int) -> dict[str, Any]:
    violations: list[str] = []
    with tempfile.TemporaryDirectory(prefix="fc-soak-") as directory:
        db = Path(directory) / "soak.sqlite"
        store = SqliteStore(db)
        try:
            # --- create both experiments through the CLI lifecycle ---
            code, _ = _cli(db, *_create_args(MAIN_ID, task_count, []))
            if code != 0:
                violations.append(f"create {MAIN_ID} exit {code}")
            code, _ = _cli(
                db,
                *_create_args(
                    UNKNOWN_ID,
                    task_count,
                    ["--cost-unknown", "--candidate-model", "soak-unknown-candidate"],
                ),
            )
            if code != 0:
                violations.append(f"create {UNKNOWN_ID} exit {code}")

            # debt3: both experiments were created through the CLI lifecycle
            # above; get_experiment returns their specs (cast is a runtime
            # no-op — a missing spec keeps its current TypeError behavior).
            main_spec = cast(dict[str, Any], store.get_experiment(MAIN_ID))
            unknown_spec = cast(dict[str, Any], store.get_experiment(UNKNOWN_ID))
            baseline_hash = main_spec["baseline_hash"]
            candidate_hash = main_spec["candidate_hash"]
            if store.active() is None:
                # Seed the baseline as the initial active version (fake-demo
                # pattern) so the rollback cycle has a target.
                store.promote(
                    baseline_hash, baseline_hash, store.load_deployment().generation
                )

            # --- criterion 1: task representation = task_count paired outcomes
            for experiment_id, spec in ((MAIN_ID, main_spec), (UNKNOWN_ID, unknown_spec)):
                if len(spec["paired_outcomes"]) != task_count:
                    violations.append(
                        f"{experiment_id} paired outcomes "
                        f"{len(spec['paired_outcomes'])} != {task_count}"
                    )
                if spec["sample_count"] != task_count:
                    violations.append(
                        f"{experiment_id} sample_count {spec['sample_count']} != {task_count}"
                    )
            if unknown_spec["cost_known"]:
                violations.append("unknown-cost experiment declares cost_known")

            # --- criterion 5: unknown-cost control runs first, stays held ---
            code_u, payload_u = _cli(db, "experiment", "run", "--id", UNKNOWN_ID)
            if payload_u.get("gate") != "INCONCLUSIVE":
                violations.append(
                    f"unknown-cost gate {payload_u.get('gate')} != INCONCLUSIVE "
                    f"reasons={payload_u.get('reasons')}"
                )
            if payload_u.get("promoted"):
                violations.append("unknown-cost experiment promoted")
            active_after_unknown = store.active()
            if active_after_unknown != baseline_hash:
                violations.append(
                    f"active {active_after_unknown} != baseline {baseline_hash} after unknown run"
                )
            unknown_trials = store.list_trials(UNKNOWN_ID)
            unknown_status = unknown_trials[0]["status"] if unknown_trials else None
            if unknown_status not in {"BILLING_UNCERTAIN", "EXECUTION_UNCERTAIN"}:
                violations.append(
                    f"unknown-cost trial status {unknown_status} not held uncertain"
                )

            # --- main run: PASS and promoted ---
            code_m, payload_m = _cli(db, "experiment", "run", "--id", MAIN_ID)
            if payload_m.get("gate") != "PASS":
                violations.append(
                    f"main gate {payload_m.get('gate')} != PASS reasons={payload_m.get('reasons')}"
                )
            if not payload_m.get("promoted"):
                violations.append("main experiment not promoted")
            if store.active() != candidate_hash:
                violations.append(f"active {store.active()} != candidate after main run")

            # --- criterion 3: duplicate dispatch = 0 on re-run ---
            trials_before = store.list_trials(MAIN_ID)
            budget_before = store.budget_snapshot(MAIN_ID)
            events_before = [
                event
                for event in store.list_events(MAIN_ID)
                if event["kind"] == "trial_finished"
            ]
            code_r, payload_r = _cli(db, "experiment", "run", "--id", MAIN_ID)
            trials_after = store.list_trials(MAIN_ID)
            budget_after = store.budget_snapshot(MAIN_ID)
            events_after = [
                event
                for event in store.list_events(MAIN_ID)
                if event["kind"] == "trial_finished"
            ]
            if not payload_r.get("resumed"):
                violations.append("re-run did not resume")
            if len(trials_after) != len(trials_before):
                violations.append(
                    f"trial count {len(trials_before)} -> {len(trials_after)} on re-run"
                )
            if budget_after["settled_total"] != budget_before["settled_total"]:
                violations.append(
                    "settled_total changed on re-run: "
                    f"{budget_before['settled_total']} -> {budget_after['settled_total']}"
                )
            if len(events_after) != len(events_before):
                violations.append(
                    f"trial_finished events {len(events_before)} -> {len(events_after)} on re-run"
                )

            # --- criterion 2: every main trial terminal ---
            if len(trials_after) < 1:
                violations.append("no trials after re-run (vacuous pass)")
            non_terminal = [
                trial["trial_id"]
                for trial in trials_after
                if trial["status"] not in TERMINAL_STATUSES
            ]
            if non_terminal:
                violations.append(f"non-terminal trials: {non_terminal}")
            terminal_count = sum(
                1 for trial in trials_after if trial["status"] in TERMINAL_STATUSES
            )

            # --- criterion 4: budget within limits (both experiments) ---
            main_budget = store.budget_snapshot(MAIN_ID)
            unknown_budget = store.budget_snapshot(UNKNOWN_ID)
            for experiment_id, snapshot in (
                (MAIN_ID, main_budget),
                (UNKNOWN_ID, unknown_budget),
            ):
                if snapshot["settled_total"] > BUDGET_LIMIT:
                    violations.append(
                        f"{experiment_id} settled {snapshot['settled_total']} "
                        f"> limit {BUDGET_LIMIT}"
                    )
                if snapshot["open_total"] > BUDGET_LIMIT:
                    violations.append(
                        f"{experiment_id} open {snapshot['open_total']} > limit {BUDGET_LIMIT}"
                    )

            # --- criterion 6: one healthy rollback cycle ---
            deployment = store.rollback()
            if deployment.active_hash != baseline_hash:
                violations.append(
                    f"rollback active {deployment.active_hash} != baseline {baseline_hash}"
                )
            rollback_generation = deployment.generation
        finally:
            store.close()

    return {
        "task_count": task_count,
        "terminal_count": terminal_count,
        "budget_used": {
            "limit_micro_usd": BUDGET_LIMIT,
            "main_settled_micro_usd": main_budget["settled_total"],
            "main_open_micro_usd": main_budget["open_total"],
            "unknown_settled_micro_usd": unknown_budget["settled_total"],
            "unknown_held_micro_usd": unknown_budget["open_total"],
        },
        "duplicate_dispatch": {
            "rerun_resumed": bool(payload_r.get("resumed")),
            "trials": len(trials_after),
            "trial_statuses": [trial["status"] for trial in trials_after],
            "settled_before_micro_usd": budget_before["settled_total"],
            "settled_after_micro_usd": budget_after["settled_total"],
            "trial_finished_events": len(events_after),
        },
        "unknown_cost": {
            "gate": payload_u.get("gate"),
            "reasons": payload_u.get("reasons"),
            "promoted": bool(payload_u.get("promoted")),
            "trial_status": unknown_status,
            "active_is_baseline": active_after_unknown == baseline_hash,
        },
        "rollback": {
            "cycles": 1,
            "active_restored_to_baseline": deployment.active_hash == baseline_hash,
            "generation_after": rollback_generation,
        },
        "violations": violations,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--task-count",
        type=int,
        default=FORMAL_TASK_COUNT,
        help=f"fake task count (formal={FORMAL_TASK_COUNT}; dev smoke e.g. {SMOKE_TASK_COUNT})",
    )
    args = parser.parse_args(argv)
    if args.task_count < 1:
        print(json.dumps({"error": "task_count must be positive"}))
        return 2

    summary = soak(args.task_count)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if summary["violations"]:
        print(f"SOAK FAIL: {len(summary['violations'])} violation(s)", file=sys.stderr)
        return 1
    print("SOAK PASS: all fixed criteria met", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
