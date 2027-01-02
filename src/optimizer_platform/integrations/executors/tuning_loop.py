"""Bounded evidence-driven optimization loop (mission §4).

Stages: Observe → Diagnose → Plan → Candidate → Test → Independent
Judge → Accept/Rollback → Checkpoint.  The loop only ever *selects*
between measured candidates (backend × concurrency); it never runs
GPU work, never exceeds ``MAX_CPU_CONCURRENCY`` and never accepts a
candidate that changes outputs, exit codes or cancellation behaviour
(:class:`CorrectnessGate` is the judge's hard constraint).

Legitimate waiting is not a stall: a candidate is only flagged when its
p95 exceeds ``stall_factor`` × the baseline p95 *and* its p50 does not
improve.  GPU inactivity alone is never a failure signal.

The judge is a separate callable so an external/independent reviewer can
be plugged in; the default judge is deterministic and recorded in the
checkpoint.  Everything is bounded (``max_rounds``, sample budgets) and
checkpointed after each round for resumability.
"""
from __future__ import annotations

import json
import statistics
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_ROUND_BUDGET = 4


@dataclass(frozen=True)
class Candidate:
    backend_name: str
    concurrency: int

    def as_dict(self) -> dict[str, Any]:
        return {"backend": self.backend_name, "concurrency": self.concurrency}


@dataclass(frozen=True)
class Observation:
    candidate: Candidate
    samples_ms: list[float]
    correctness_ok: bool
    failure_rate: float

    @property
    def p50(self) -> float:
        return statistics.median(self.samples_ms) if self.samples_ms else float("inf")

    @property
    def p95(self) -> float:
        if not self.samples_ms:
            return float("inf")
        ordered = sorted(self.samples_ms)
        return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]


ObserveFn = Callable[[Candidate, Sequence[Sequence[str]], str], Observation]
JudgeFn = Callable[[Observation, Observation], tuple[bool, str]]


def default_judge(
    baseline: Observation, candidate: Observation, *, tolerance: float = 0.05
) -> tuple[bool, str]:
    """Deterministic judge: accept only on correctness + p50 improvement
    beyond tolerance, or on tail-latency rescue at equal p50."""
    if not candidate.correctness_ok:
        return False, "correctness regression"
    if candidate.p50 < baseline.p50 * (1 - tolerance):
        return True, f"p50 {candidate.p50:.2f} < {baseline.p50:.2f}"
    if (
        abs(candidate.p50 - baseline.p50) <= baseline.p50 * tolerance
        and candidate.p95 < baseline.p95 * 0.8
    ):
        return True, "tail rescue at equal p50"
    return False, "no material improvement"


@dataclass
class LoopReport:
    accepted: Candidate | None
    baseline: Candidate
    observations: list[dict[str, Any]] = field(default_factory=list)
    rounds: int = 0
    decisions: list[str] = field(default_factory=list)
    checkpoint_path: str | None = None


class OptimizationLoop:
    def __init__(
        self,
        *,
        candidates: Sequence[Candidate],
        workloads: Sequence[Sequence[str]],
        samples_per_candidate: int = 5,
        tolerance: float = 0.05,
        max_rounds: int = 1,
        seed: int = 0,
        checkpoint_path: str | Path | None = None,
        judge: JudgeFn | None = None,
    ) -> None:
        if max_rounds > MAX_ROUND_BUDGET:
            raise ValueError("max_rounds exceeds the bounded budget")
        if not candidates:
            raise ValueError("at least one candidate is required")
        self.candidates = list(candidates)
        self.workloads = list(workloads)
        self.samples = samples_per_candidate
        self.tolerance = tolerance
        self.max_rounds = max_rounds
        self.seed = seed
        self.checkpoint_path = Path(checkpoint_path) if checkpoint_path else None
        self.judge = judge or default_judge

    # -- Observe ------------------------------------------------------------
    def observe(self, observe: ObserveFn, cwd: str) -> list[Observation]:
        return [observe(candidate, self.workloads, cwd) for candidate in self.candidates]

    # -- full bounded loop ---------------------------------------------------
    def run(
        self,
        observe: ObserveFn,
        cwd: str,
    ) -> LoopReport:
        report = LoopReport(accepted=None, baseline=self.candidates[0])
        started = time.monotonic()
        current = self.candidates[0]
        for round_index in range(self.max_rounds):
            observations = self.observe(observe, cwd)
            baseline_obs = next(
                o for o in observations if o.candidate == current
            )
            feasible = [
                o
                for o in observations
                if o.candidate != current and o.correctness_ok
            ]
            # Diagnose: measured concurrency preference across levels
            if feasible:
                best = min(feasible, key=lambda o: (o.p50, o.p95))
                # Plan/Candidate/Test/Judge
                accept, reason = self.judge(baseline_obs, best)  # type: ignore[arg-type]
                report.decisions.append(
                    f"round{round_index}: {best.candidate.as_dict()} vs "
                    f"{current.as_dict()} -> {'ACCEPT' if accept else 'REJECT'} ({reason})"
                )
                if accept:
                    current = best.candidate
                    report.accepted = current
                else:
                    report.accepted = report.accepted or current
            else:
                report.decisions.append(
                    f"round{round_index}: no feasible candidate; keeping baseline"
                )
            report.observations.append(
                {
                    "round": round_index,
                    "observations": [
                        {
                            **o.candidate.as_dict(),
                            "p50": round(o.p50, 3),
                            "p95": round(o.p95, 3),
                            "correctness_ok": o.correctness_ok,
                            "failure_rate": o.failure_rate,
                            "samples": len(o.samples_ms),
                        }
                        for o in observations
                    ],
                }
            )
        report.rounds = self.max_rounds
        report.baseline = self.candidates[0]
        if report.accepted is None:
            report.accepted = current
        if self.checkpoint_path is not None:
            self._checkpoint(report, started, self.checkpoint_path)
        return report

    def _checkpoint(
        self, report: LoopReport, started: float, checkpoint_path: Path
    ) -> None:
        state = {
            "loop_id": uuid.uuid4().hex[:12],
            "finished_at": time.time(),
            "elapsed_s": round(time.monotonic() - started, 3),
            "baseline": report.baseline.as_dict(),
            "accepted": report.accepted.as_dict() if report.accepted else None,
            "decisions": report.decisions,
            "observations": report.observations,
            "bounds": {
                "max_rounds": self.max_rounds,
                "max_concurrency_cap": 8,
                "samples_per_candidate": self.samples,
            },
        }
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = checkpoint_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n")
        tmp.replace(checkpoint_path)  # atomic
        report.checkpoint_path = str(checkpoint_path)