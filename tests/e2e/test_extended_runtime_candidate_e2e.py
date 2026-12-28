"""M2 evidence: extended runtime candidate E2E through the bootstrap path.

A fully configured candidate (``planning`` + ``memory_policy`` enabled) runs
through :func:`build_executable_application` -> ``run_executable`` -- the same
bootstrap composition the CLI uses for ``experiment run --runtime-config`` --
with the local harness executor and fake subprocess backends only (no network,
no credentials, no model download).

The test pins three guarantees:

(a) the executor applied the configured surfaces: applied-surface metadata is
    referenceable from the persisted execution evidence (and the baseline
    evidence, which did not configure them, contrasts with it);
(b) the paired gate reaches a terminal verdict -- PASS with promotion --
    instead of an absence-driven INCONCLUSIVE;
(c) re-running resumes the same trial: no duplicate trials, and reservation
    settlement stays consistent (idempotency key and settled budget intact).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from optimizer_platform.bootstrap.runtime import (
    build_executable_application,
    load_runtime_config,
)
from optimizer_platform.contracts.candidate import canonical_hash
from optimizer_platform.infrastructure.persistence.sqlite_store import SqliteStore

EXPERIMENT_ID = "extended-e2e"
TASK_REVISION = "r1"
ENVIRONMENT_DIGEST = "env-1"
VERIFIER_REVISION = "verifier-1"


def _task_command() -> list[str]:
    """Shared fake task backend.

    Reads the sample index from the first input line (memory context is
    appended below it), branches on ``model_ref.txt``, and writes the score
    artifact the verifier reads.  The baseline branch is deliberately slower
    so the cost gate compares real measured local-compute costs instead of a
    tie.
    """

    # debt3 allowlist: joining the script-line list is more readable than
    # one f-string; the join is kept (runtime behavior unchanged).
    script = "\n".join(  # noqa: FLY002
        [
            "import time",
            "from pathlib import Path",
            "lines = Path('input.txt').read_text().splitlines()",
            "index = int(lines[0])",
            "model_ref_path = Path('model_ref.txt')",
            "model = model_ref_path.read_text() if model_ref_path.exists() else ''",
            "if model == 'base':",
            "    time.sleep(0.5)",
            "    scores = [0.5, 0.55]",
            "else:",
            "    scores = [0.8, 0.8]",
            "Path('score.txt').write_text(str(scores[index]))",
            "print(scores[index])",
        ]
    )
    return [sys.executable, "-c", script]


def _planner_command() -> list[str]:
    return [sys.executable, "-c", "print('planner')"]


def _verifier_command() -> list[str]:
    return [
        sys.executable,
        "-c",
        ("import json; from pathlib import Path; "
        "print(json.dumps({'score': float(Path('score.txt').read_text()), "
        "'success': True}))"),
    ]


def _candidate_config(planner: list[str]) -> dict:
    return {
        "model_ref": "candidate",
        "planning": {
            "enabled": True,
            "commands": {"planner": planner},
            "role_costs": {"planner": 0},
        },
        "memory_policy": {
            "enabled": True,
            "allowed_splits": ["train", "validation"],
            "save": {"key": "hint", "value": "prefer-short"},
            "search": "hint",
        },
    }


def _runtime_config(tmp_path: Path, tasks: list[dict], registry: list[dict]) -> dict:
    return {
        "executor": "local",
        "workspace_root": str(tmp_path / "workspaces"),
        "tasks": tasks,
        "task_registry": registry,
        "verifiers": {"score": _verifier_command()},
        "allowed_commands": [_task_command(), _planner_command()],
        "timeout_seconds": 10,
        "local_compute_rate_micro_usd_per_second": 1000,
        "optimizer": {"type": "none"},
        "reservation_micro_usd": 1_000_000,
        "baseline_reservation_micro_usd": 1_000_000,
    }


def test_extended_runtime_candidate_e2e(tmp_path) -> None:
    main_command = _task_command()
    planner_command = _planner_command()
    tasks = [
        {
            "task_id": f"t{index}",
            "revision": TASK_REVISION,
            "split": "validation",
            "input": str(offset),
            "command": main_command,
            "verifier_ref": "score",
            "environment_digest": ENVIRONMENT_DIGEST,
        }
        for index, offset in enumerate((0, 1), start=1)
    ]
    registry = [
        {
            "task_id": task["task_id"],
            "revision": TASK_REVISION,
            "verifier_ref": "score",
            "split": "validation",
            "environment_digest": ENVIRONMENT_DIGEST,
            "verifier_revision": VERIFIER_REVISION,
        }
        for task in tasks
    ]
    baseline_config = {"model_ref": "base"}
    candidate_config = _candidate_config(planner_command)
    baseline_hash = canonical_hash(baseline_config)
    candidate_hash = canonical_hash(candidate_config)
    trial_key = f"{EXPERIMENT_ID}:{candidate_hash}:{TASK_REVISION}:1"
    baseline_key = f"baseline:{baseline_hash}:{TASK_REVISION}:{ENVIRONMENT_DIGEST}"

    store = SqliteStore(tmp_path / "extended-e2e.sqlite")
    try:
        store.create_experiment(
            experiment_id=EXPERIMENT_ID,
            baseline=baseline_config,
            candidate=candidate_config,
            budget_limit=10_000_000,
            quality_floor=0.5,
            tolerance=0.0,
            min_samples=2,
            baseline_quality=1.0,
            candidate_quality=1.0,
        )
        config_path = tmp_path / "runtime.json"
        config_path.write_text(
            json.dumps(_runtime_config(tmp_path, tasks, registry)), encoding="utf-8"
        )

        # --- first run: candidate -> experiment -> promotion ---
        application = build_executable_application(
            store, EXPERIMENT_ID, load_runtime_config(config_path)
        )
        result = application.run_executable(EXPERIMENT_ID)

        # (a) applied-surface metadata is referenceable after the run.
        spec = store.get_experiment(EXPERIMENT_ID)
        assert spec is not None
        assert spec["execution_mode"] == "executable"
        assert [task["task_id"] for task in spec["tasks"]] == ["t1", "t2"]
        persisted = store.get_execution(trial_key)
        assert persisted is not None
        assert persisted.idempotency_key == trial_key
        outputs = persisted.output
        assert isinstance(outputs, list) and len(outputs) == 2
        for output, task in zip(outputs, tasks):
            applied = set(output["applied_surfaces"])
            assert {"planning", "memory_policy"} <= applied
            assert output["planning"] == {
                "planner_calls": 1,
                "replan_calls": 0,
                "replan_on": [],
            }
            assert [call["role"] for call in output["calls"]] == ["planner", "main"]
            memory = output["memory"]
            assert memory["split"] == "validation"
            assert memory["saved"] == ["hint"]
            assert any(
                match["key"] == "hint" and match["value"] == "prefer-short"
                for match in memory["matches"]
            )
            # The memory surface actually reached the task input on disk.
            input_text = (Path(output["workspace"]) / "input.txt").read_text(
                encoding="utf-8"
            )
            assert input_text.splitlines()[0] == task["input"]
            assert "memory[hint]: prefer-short" in input_text
            # Sub-task evidence is referenceable under the trial key.
            assert store.get_execution(f"{trial_key}:{task['task_id']}") is not None

        # Contrast: the baseline never configured the extended surfaces, so
        # its evidence must not claim they were applied.
        baseline_run = store.get_execution(baseline_key)
        assert baseline_run is not None
        assert len(baseline_run.output) == 2
        for output in baseline_run.output:
            assert output["applied_surfaces"] == ["model_ref"]
            assert "planning" not in output and "memory" not in output
            baseline_input = (Path(output["workspace"]) / "input.txt").read_text(
                encoding="utf-8"
            )
            assert "memory[" not in baseline_input

        # (b) the paired gate is terminal: PASS with promotion, not an
        # absence-driven INCONCLUSIVE.
        assert result.gate_status == "PASS"
        assert result.reasons == ()
        assert result.promoted is True
        assert result.candidate_hash == candidate_hash
        assert store.active() == candidate_hash
        assert any(
            row["to_hash"] == candidate_hash for row in store.list_promotions()
        )
        report = store.get_evaluation(EXPERIMENT_ID, candidate_hash)
        assert report is not None
        assert report.gate_status == "PASS"

        # (c) settlement consistency after the first run.
        trials = store.list_trials(EXPERIMENT_ID)
        assert len(trials) == 1
        trial = trials[0]
        assert trial["status"] == "SUCCEEDED"
        assert trial["idempotency_key"] == trial_key
        assert trial["actual_cost"] == persisted.cost_micro_usd
        snapshot = store.snapshot(EXPERIMENT_ID)
        assert snapshot["open_reservations"] == []
        assert snapshot["unknown_reservations"] == []
        baseline_run_result = store.get_execution(baseline_key)
        assert baseline_run_result is not None
        assert baseline_run_result.cost_micro_usd is not None
        assert persisted.cost_micro_usd is not None
        assert snapshot["settled_total"] == (
            baseline_run_result.cost_micro_usd + persisted.cost_micro_usd
        )

        # --- second run: resume without duplicating the trial ---
        resumed = application.run_executable(EXPERIMENT_ID)
        assert resumed.resumed is True
        assert resumed.gate_status == "PASS"
        assert resumed.candidate_hash == candidate_hash
        assert resumed.promoted is False  # already the active deployment
        trials_after = store.list_trials(EXPERIMENT_ID)
        assert len(trials_after) == 1
        assert trials_after[0]["trial_id"] == trial["trial_id"]
        assert trials_after[0]["idempotency_key"] == trial_key
        assert trials_after[0]["status"] == "SUCCEEDED"
        snapshot_after = store.snapshot(EXPERIMENT_ID)
        assert snapshot_after["open_reservations"] == []
        assert snapshot_after["unknown_reservations"] == []
        assert snapshot_after["settled_total"] == snapshot["settled_total"]
        # The persisted candidate evidence was not rewritten by the resume.
        resumed_execution = store.get_execution(trial_key)
        assert resumed_execution is not None
        assert resumed_execution.cost_micro_usd == (
            persisted.cost_micro_usd
        )
    finally:
        store.close()
