"""Pure measurement primitives for context-compression audits.

The functions in this module intentionally know nothing about subprocesses,
tokenizers, or candidate adapters.  Raw command output is not included in the
serialized measurement, so a report cannot accidentally copy a secret from a
candidate response into an evidence file.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class MarkerCheck:
    """A caller-labelled exact-byte marker check."""

    label: str
    present: bool

    def to_payload(self) -> dict[str, object]:
        return {"label": self.label, "present": self.present}


@dataclass(frozen=True)
class Measurement:
    """The observable result of comparing two byte strings."""

    baseline_bytes: int
    candidate_bytes: int
    reduction_percent: float | None
    status: str
    reasons: tuple[str, ...]
    markers: tuple[MarkerCheck, ...] = ()
    exit_code: int | None = 0
    timed_out: bool = False
    output_capped: bool = False
    duration_seconds: float | None = None

    def to_payload(self) -> dict[str, object]:
        """Return a JSON-safe payload without raw output or marker values."""

        return {
            "status": self.status,
            "reasons": list(self.reasons),
            "baseline_bytes": self.baseline_bytes,
            "candidate_bytes": self.candidate_bytes,
            "reduction_percent": self.reduction_percent,
            "must_keep": [marker.to_payload() for marker in self.markers],
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "output_capped": self.output_capped,
            "duration_seconds": self.duration_seconds,
        }


def measure_output(
    baseline: bytes,
    candidate: bytes,
    *,
    must_keep: Mapping[str, bytes] | None = None,
    exit_code: int | None = 0,
    timed_out: bool = False,
    output_capped: bool = False,
    duration_seconds: float | None = None,
) -> Measurement:
    """Compare baseline/candidate bytes and apply the audit safety gate.

    A smaller response is necessary but not sufficient: every labelled marker
    must occur as an exact byte sequence, and timeout, nonzero exit, and output
    truncation are failures.  An empty baseline cannot support a percentage and
    is therefore ``INCONCLUSIVE`` rather than a misleading 0% or 100% result.
    """

    baseline = bytes(baseline)
    candidate = bytes(candidate)
    markers = tuple(
        MarkerCheck(label=label, present=marker in candidate)
        for label, marker in (must_keep or {}).items()
    )
    reasons: list[str] = []
    if exit_code is None:
        reasons.append("exit_status_unknown")
    elif exit_code != 0:
        reasons.append("nonzero_exit")
    if timed_out:
        reasons.append("timeout")
    if output_capped:
        reasons.append("output_cap_exceeded")
    if any(not marker.present for marker in markers):
        reasons.append("missing_must_keep")

    reduction_percent: float | None
    if baseline:
        reduction_percent = 100.0 * (len(baseline) - len(candidate)) / len(baseline)
        if len(candidate) >= len(baseline):
            reasons.append("no_byte_reduction")
    else:
        reduction_percent = None
        reasons.append("empty_baseline")

    execution_failure = (
        exit_code is None or exit_code != 0 or timed_out or output_capped
    )
    if (
        execution_failure
        or "missing_must_keep" in reasons
        or "no_byte_reduction" in reasons
    ):
        status = "FAIL"
    elif not baseline or exit_code is None:
        status = "INCONCLUSIVE"
    else:
        status = "PASS"

    return Measurement(
        baseline_bytes=len(baseline),
        candidate_bytes=len(candidate),
        reduction_percent=reduction_percent,
        status=status,
        reasons=tuple(reasons),
        markers=markers,
        exit_code=exit_code,
        timed_out=timed_out,
        output_capped=output_capped,
        duration_seconds=duration_seconds,
    )
