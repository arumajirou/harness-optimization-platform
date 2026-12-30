"""Independent verifier adapter for executable task evidence.

Verifier commands are registered by the operator and run with ``shell=False``
in the workspace recorded by an execution.  Candidate output is never trusted
as a substitute for a verifier verdict.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from optimizer_platform.contracts.evaluation import EvaluationReport, PairedTaskOutcome
from optimizer_platform.contracts.execution import ExecutionResult
from optimizer_platform.modules.evaluation.domain import GatePolicy, evaluate_gate


class IndependentVerifier:
    """Run registered verifiers and evaluate paired task outcomes."""

    def __init__(
        self,
        *,
        verifiers: Mapping[str, tuple[str, ...]],
        task_registry: Mapping[tuple[str, str], Mapping[str, Any]],
        workspace_root: str | Path,
        timeout_seconds: float = 10.0,
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
        ):
            raise ValueError("verifier timeout must be positive")
        self._verifiers: dict[str, tuple[str, ...]] = {}
        for name, command in verifiers.items():
            if not isinstance(name, str) or not name or not command:
                raise ValueError("verifier names and commands must be non-empty")
            if any(
                not isinstance(argument, str) or not argument for argument in command
            ):
                raise ValueError("verifier commands must contain non-empty strings")
            self._verifiers[name] = tuple(command)
        self._task_registry = {
            (str(key[0]), str(key[1])): dict(value)
            for key, value in task_registry.items()
        }
        self._workspace_root = Path(workspace_root).resolve()
        self._timeout = float(timeout_seconds)

    @staticmethod
    def _hold(
        reasons: list[str],
        baseline: ExecutionResult,
        candidate: ExecutionResult,
    ) -> EvaluationReport:
        return EvaluationReport(
            gate_status="INCONCLUSIVE",
            reasons=tuple(dict.fromkeys(reasons)),
            baseline_cost=baseline.cost_breakdown,
            candidate_cost=candidate.cost_breakdown,
            baseline_hash=baseline.config_hash or None,
            candidate_hash=candidate.config_hash or None,
            task_revision=candidate.task_revision or None,
            environment_revision=candidate.environment_revision or None,
            evidence_id=candidate.idempotency_key or None,
        )

    @staticmethod
    def _outputs(result: ExecutionResult) -> list[Mapping[str, Any]]:
        output = result.output
        if isinstance(output, list):
            return [item for item in output if isinstance(item, Mapping)]
        if isinstance(output, Mapping) and isinstance(output.get("tasks"), list):
            return [item for item in output["tasks"] if isinstance(item, Mapping)]
        if isinstance(output, Mapping) and "task" in output and "workspace" in output:
            return [output]
        return []

    def _workspace(self, value: Any) -> Path | None:
        if not isinstance(value, str):
            return None
        workspace = Path(value).resolve()
        try:
            workspace.relative_to(self._workspace_root)
        except ValueError:
            return None
        return workspace if workspace.is_dir() else None

    def _verify(
        self,
        output: Mapping[str, Any],
        verifier_ref: str,
    ) -> tuple[float | None, bool | None, str | None]:
        workspace = self._workspace(output.get("workspace"))
        if workspace is None:
            return None, None, "workspace_identity_mismatch"
        command = self._verifiers.get(verifier_ref)
        if command is None:
            return None, None, "unsupported_verifier"
        try:
            completed = subprocess.run(
                command,
                cwd=workspace,
                env={
                    "PATH": os.environ.get("PATH", ""),
                    "PYTHONHASHSEED": "0",
                    "LANG": "C.UTF-8",
                },
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=self._timeout,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired:
            return None, None, "verifier_timeout"
        except OSError:
            return None, None, "verifier_start_failed"
        if completed.returncode != 0:
            return 0.0, False, None
        try:
            lines = [
                line
                for line in completed.stdout.decode("utf-8", "replace").splitlines()
                if line.strip()
            ]
            data = json.loads(lines[-1]) if lines else None
            if not isinstance(data, Mapping):
                raise ValueError("verifier output must be an object")  # noqa: TRY004
            score = float(data["score"])
            success = data["success"]
            if (
                not math.isfinite(score)
                or not 0.0 <= score <= 1.0
                or not isinstance(success, bool)
            ):
                raise ValueError("invalid verifier score")
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            return None, None, "verifier_invalid_output"
        return score, success, None

    def evaluate(
        self,
        baseline: ExecutionResult,
        candidate: ExecutionResult,
        policy: Any,
    ) -> EvaluationReport:
        reasons: list[str] = []
        for label, check_result in (("baseline", baseline), ("candidate", candidate)):
            if (
                not check_result.is_terminal()
                or check_result.terminal_status != "SUCCEEDED"
            ):
                reasons.append(f"{label}_execution_not_successful")
            if check_result.billing_state in {"UNKNOWN", "UNCERTAIN"}:
                reasons.append(f"{label}_billing_reconciliation_required")
        if not baseline.config_hash or not candidate.config_hash:
            reasons.append("evidence_identity_mismatch")
        if (
            not baseline.task_revision
            or baseline.task_revision != candidate.task_revision
        ):
            reasons.append("task_revision_mismatch")
        if (
            not baseline.environment_revision
            or baseline.environment_revision != candidate.environment_revision
        ):
            reasons.append("environment_revision_mismatch")
        if baseline.verifier_revision != candidate.verifier_revision:
            reasons.append("verifier_revision_mismatch")
        if reasons:
            return self._hold(reasons, baseline, candidate)

        baseline_outputs = self._outputs(baseline)
        candidate_outputs = self._outputs(candidate)
        if not baseline_outputs or len(baseline_outputs) != len(candidate_outputs):
            return self._hold(["paired_evidence_required"], baseline, candidate)

        baseline_by_id: dict[tuple[str, str], Mapping[str, Any]] = {}
        candidate_by_id: dict[tuple[str, str], Mapping[str, Any]] = {}
        for target, outputs in (
            (baseline_by_id, baseline_outputs),
            (candidate_by_id, candidate_outputs),
        ):
            for output in outputs:
                task = output.get("task")
                if not isinstance(task, Mapping):
                    return self._hold(["task_identity_missing"], baseline, candidate)
                task_id = task.get("task_id")
                revision = task.get("revision", task.get("task_revision"))
                if not task_id or not revision:
                    return self._hold(["task_identity_missing"], baseline, candidate)
                key = (str(task_id), str(revision))
                if key in target:
                    return self._hold(["duplicate_task_identity"], baseline, candidate)
                target[key] = output
        if set(baseline_by_id) != set(candidate_by_id):
            return self._hold(["paired_evidence_mismatch"], baseline, candidate)

        pairs: list[PairedTaskOutcome] = []
        splits: set[str] = set()
        for key in sorted(baseline_by_id):
            task_id, revision = key
            expected = self._task_registry.get(key)
            if expected is None:
                return self._hold(["task_identity_unknown"], baseline, candidate)
            baseline_output = baseline_by_id[key]
            candidate_output = candidate_by_id[key]
            for side_result, output in (
                (baseline, baseline_output),
                (candidate, candidate_output),
            ):
                task = output["task"]
                if (
                    task.get("verifier_ref") != expected.get("verifier_ref")
                    or task.get("split") != expected.get("split")
                    or task.get("environment_digest")
                    != expected.get("environment_digest")
                    or side_result.environment_revision
                    != expected.get("environment_digest")
                ):
                    return self._hold(["task_identity_mismatch"], baseline, candidate)
                if (
                    expected.get("verifier_revision") is not None
                    and expected["verifier_revision"] != side_result.verifier_revision
                ):
                    return self._hold(
                        ["verifier_revision_mismatch"], baseline, candidate
                    )

            mandatory = list(
                dict.fromkeys(
                    [expected["verifier_ref"], *expected.get("mandatory_verifiers", [])]
                )
            )
            allowed = set(expected.get("allowed_verifiers", mandatory))
            candidate_config = (
                candidate.config if isinstance(candidate.config, Mapping) else {}
            )
            requested = candidate_config.get(
                "verification_order", expected.get("verification_order", mandatory)
            )
            additional = candidate_config.get("additional_verifiers", [])
            if (
                not isinstance(requested, (list, tuple))
                or not isinstance(additional, (list, tuple))
                or any(
                    not isinstance(ref, str) or not ref
                    for ref in [*requested, *additional]
                )
            ):
                return self._hold(["invalid_verification_order"], baseline, candidate)
            plan = list(dict.fromkeys([*requested, *additional]))
            if not plan or any(ref not in allowed for ref in plan):
                return self._hold(["unsupported_verifier"], baseline, candidate)
            if any(ref not in plan for ref in mandatory):
                return self._hold(
                    ["mandatory_verification_omitted"], baseline, candidate
                )
            verification_policy = candidate_config.get("verification_policy", {})
            if isinstance(verification_policy, Mapping) and verification_policy.get(
                "skip_mandatory", False
            ):
                return self._hold(
                    ["mandatory_verification_omitted"], baseline, candidate
                )

            baseline_checks = [self._verify(baseline_output, ref) for ref in plan]
            candidate_checks = [self._verify(candidate_output, ref) for ref in plan]
            errors = [
                check[2] for check in [*baseline_checks, *candidate_checks] if check[2]
            ]
            if errors:
                return self._hold(errors, baseline, candidate)
            if any(check[1] is False for check in baseline_checks):
                return self._hold(["baseline_verification_failed"], baseline, candidate)
            # debt3: the error filter above rejects every check whose score
            # is None; the casts are runtime no-ops.
            baseline_score = sum(
                cast(float, check[0]) for check in baseline_checks
            ) / len(plan)
            candidate_score = sum(
                cast(float, check[0]) for check in candidate_checks
            ) / len(plan)
            pairs.append(
                PairedTaskOutcome(
                    task_id=task_id,
                    baseline=baseline_score,
                    candidate=candidate_score,
                    task_revision=revision,
                    baseline_verifier_success=all(
                        check[1] is True for check in baseline_checks
                    ),
                    candidate_verifier_success=all(
                        check[1] is True for check in candidate_checks
                    ),
                )
            )
            splits.add(str(expected.get("split")))
        if len(splits) != 1:
            return self._hold(["evaluation_split_mismatch"], baseline, candidate)
        split = splits.pop()
        gate_policy = (
            policy if isinstance(policy, GatePolicy) else GatePolicy(**dict(policy))
        )
        result = evaluate_gate(
            gate_policy,
            paired_outcomes=pairs,
            baseline_cost=baseline.cost_breakdown,
            candidate_cost=candidate.cost_breakdown,
            strict_evidence=True,
        )
        return replace(
            result.to_report(),
            baseline_hash=baseline.config_hash,
            candidate_hash=candidate.config_hash,
            task_revision=candidate.task_revision,
            environment_revision=candidate.environment_revision,
            evidence_id=candidate.idempotency_key,
            evaluation_split=split,
            final_holdout_confirmed=False if split != "test" else None,
        )
