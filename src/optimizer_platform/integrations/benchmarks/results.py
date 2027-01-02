"""Read native scorer artifacts without changing their scoring rules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from optimizer_platform.contracts.benchmark import TaskScore


def read_records(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def _boolean(value: Any) -> float | None:
    if isinstance(value, bool):
        return float(value)
    return None


def parse_results(
    suite: str, path: Path, *, metric: str | None = None
) -> list[TaskScore]:
    if path.is_dir():
        names = sorted(path.rglob("result.json"))
        scores = [
            score for p in names for score in parse_results(suite, p, metric=metric)
        ]
        return scores
    data = read_records(path)
    evidence = str(path.resolve())
    if suite in {"terminal-bench", "swe-bench-pro"}:
        if isinstance(data, dict) and "trials" in data:
            scores = []
            for trial in data["trials"]:
                error = trial.get("exception_info")
                rewards = (trial.get("verifier_result") or {}).get("rewards") or {}
                reward = rewards.get(metric or "reward")
                scores.append(
                    TaskScore(
                        str(trial["task_name"]),
                        None if error or reward is None else float(reward),
                        "native_trial_error"
                        if error
                        else "missing_reward"
                        if reward is None
                        else None,
                        evidence=evidence,
                    )
                )
            return scores
        if not isinstance(data, dict) or "task_name" not in data:
            return []  # Job-level summary is not per-task evidence.
        error = data.get("exception_info")
        rewards = (data.get("verifier_result") or {}).get("rewards") or {}
        reward = rewards.get(metric or "reward")
        if error or reward is None:
            return [
                TaskScore(
                    str(data["task_name"]),
                    None,
                    "native_trial_error" if error else "missing_reward",
                    evidence=evidence,
                )
            ]
        return [TaskScore(str(data["task_name"]), float(reward), evidence=evidence)]
    if suite.startswith("evalplus-"):
        if not isinstance(data, dict) or not isinstance(data.get("eval"), dict):
            raise ValueError("EvalPlus artifact requires per-task eval records")
        result = []
        for task_id, attempts in data["eval"].items():
            if not attempts or any(
                "base_status" not in a or "plus_status" not in a for a in attempts
            ):
                result.append(
                    TaskScore(
                        task_id, None, "missing_extended_test_status", evidence=evidence
                    )
                )
            else:
                score = sum(
                    a["base_status"] == "pass" and a["plus_status"] == "pass"
                    for a in attempts
                ) / len(attempts)
                result.append(TaskScore(task_id, score, evidence=evidence))
        return result
    if suite.startswith("swe-bench-"):
        if not isinstance(data, dict) or "resolved_ids" not in data:
            raise ValueError("SWE-bench artifact requires resolved_ids")
        result = [
            TaskScore(str(t), 1.0, evidence=evidence) for t in data["resolved_ids"]
        ]
        result.extend(
            TaskScore(str(t), 0.0, evidence=evidence)
            for t in data.get("unresolved_ids", [])
        )
        for key in ("error_ids", "not_generated_ids", "incomplete_ids"):
            result.extend(
                TaskScore(str(t), None, key, evidence=evidence)
                for t in data.get(key, [])
            )
        return result
    if suite == "lm-eval":
        if not isinstance(data, dict) or not isinstance(data.get("results"), dict):
            raise ValueError("lm-eval artifact requires results")
        result = []
        for task, metrics in data["results"].items():
            keys = [
                k
                for k, v in metrics.items()
                if isinstance(v, (int, float))
                and not isinstance(v, bool)
                and "stderr" not in k
            ]
            selected = metric
            if selected is None:
                if len(keys) != 1:
                    raise ValueError(f"select an explicit metric for {task}: {keys}")
                selected = keys[0]
            if selected not in metrics:
                result.append(
                    TaskScore(task, None, "missing_metric", evidence=evidence)
                )
            else:
                result.append(
                    TaskScore(task, float(metrics[selected]), evidence=evidence)
                )
        return result
    rows = (
        data.get("rows", [])
        if isinstance(data, dict) and suite == "harness-surfaces"
        else data
    )
    if not isinstance(rows, list):
        raise ValueError(f"{suite} artifact requires a list of task records")
    result = []
    for row in rows:
        error = None
        if suite == "bfcl":
            if "id" not in row:  # Native aggregate accuracy header.
                continue
            task_id, score = str(row["id"]), _boolean(row.get("valid"))
        elif suite == "longbench":
            task_id, score = str(row["_id"]), _boolean(row.get("judge"))
        elif suite == "longmemeval":
            task_id = str(row["question_id"])
            score = _boolean((row.get("autoeval_label") or {}).get("label"))
        elif suite == "livecodebench":
            task_id = str(row["question_id"])
            graded = row.get("graded_list")
            score = (
                sum(graded) / len(graded)
                if isinstance(graded, list)
                and graded
                and all(isinstance(v, bool) for v in graded)
                else None
            )
        elif suite == "harness-surfaces":
            task_id = str(row["surface_id"])
            # Guards are expected to reject weakening; this is coverage, not a model score.
            score = (
                float(row["decision"] in {"ADOPT", "REJECT", "HOLD"})
                if row.get("decision")
                else None
            )
        else:
            raise ValueError(f"unsupported benchmark: {suite}")
        if score is None:
            error = "missing_native_verdict"
        result.append(TaskScore(task_id, score, error, evidence=evidence))
    return result
