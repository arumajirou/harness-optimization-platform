"""Audit orchestration for isolated context-compression candidates."""

from __future__ import annotations

import hashlib
import json
import platform
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from optimizer_platform.integrations.context_compression.measurement import (
    measure_output,
)
from optimizer_platform.integrations.context_compression.runner import (
    CommandResult,
    IsolatedCommandRunner,
)

_STATUSES = ("PASS", "FAIL", "INCONCLUSIVE", "NOT_RUN")


@dataclass(frozen=True)
class CandidateSpec:
    """Declarative candidate metadata and a local command contract.

    Commands are intentionally not serialized into reports: an argument can
    contain a credential even when the candidate itself is public.
    """

    name: str
    url: str
    commit: str
    license: str
    command: tuple[str, ...] = ()
    must_keep: Mapping[str, bytes] = field(default_factory=dict)
    timeout: float = 5.0
    max_output_bytes: int = 65_536
    requires_network: bool = False
    requires_secrets: bool = False
    retrievable: bool = False
    retrieve_command: tuple[str, ...] = ()
    executable: bool = False
    status: str = "NOT_RUN"
    reason: str = "not executed"
    next_step: str = ""
    capability: str = "tool_output"

    def __post_init__(self) -> None:
        object.__setattr__(self, "command", tuple(self.command))
        object.__setattr__(self, "retrieve_command", tuple(self.retrieve_command))
        object.__setattr__(self, "must_keep", dict(self.must_keep))
        if not self.name or not self.url.startswith("https://"):
            raise ValueError("candidate name and HTTPS URL are required")
        if not re.fullmatch(r"[0-9a-fA-F]{40}", self.commit):
            raise ValueError("candidate commit must be a full 40-character SHA")
        if self.timeout <= 0 or self.max_output_bytes <= 0:
            raise ValueError("candidate timeout and output cap must be positive")
        if self.status not in _STATUSES:
            raise ValueError(f"invalid candidate status: {self.status}")

    def to_payload(self) -> dict[str, object]:
        """Return metadata without commands or raw must-keep marker values."""

        return {
            "name": self.name,
            "url": self.url,
            "commit": self.commit,
            "license": self.license,
            "capability": self.capability,
            "must_keep": list(self.must_keep),
            "timeout": self.timeout,
            "max_output_bytes": self.max_output_bytes,
            "requires_network": self.requires_network,
            "requires_secrets": self.requires_secrets,
            "retrievable": self.retrievable,
            "executable": self.executable,
            "status": self.status,
            "reason": self.reason,
            "next_step": self.next_step,
        }


class CompressionAdapter(Protocol):
    def compress(self, baseline: bytes, work_dir: Path) -> CommandResult:
        """Compress baseline bytes in a caller-owned isolated directory."""


class CommandCompressionAdapter:
    """Adapt a reviewed stdin/stdout command to the common adapter contract."""

    def __init__(self, spec: CandidateSpec) -> None:
        self.spec = spec

    def compress(self, baseline: bytes, work_dir: Path) -> CommandResult:
        if not self.spec.command:
            raise ValueError(f"candidate {self.spec.name} has no command")
        return IsolatedCommandRunner(work_dir).run(
            self.spec.command,
            input_bytes=baseline,
            timeout=self.spec.timeout,
            max_output_bytes=self.spec.max_output_bytes,
            requires_network=self.spec.requires_network,
            requires_secrets=self.spec.requires_secrets,
        )

    def retrieve(self, candidate: bytes, baseline: bytes, work_dir: Path) -> CommandResult:
        del baseline
        if not self.spec.retrieve_command:
            raise NotImplementedError("candidate has no retrieval command")
        return IsolatedCommandRunner(work_dir / "retrieval").run(
            self.spec.retrieve_command,
            input_bytes=candidate,
            timeout=self.spec.timeout,
            max_output_bytes=self.spec.max_output_bytes,
            requires_network=self.spec.requires_network,
            requires_secrets=self.spec.requires_secrets,
        )


def not_run_candidate(spec: CandidateSpec) -> dict[str, object]:
    """Represent an unexecuted or non-comparable candidate explicitly."""

    return {
        "candidate": spec.to_payload(),
        "status": spec.status,
        "reason": spec.reason,
        "next_step": spec.next_step,
        "run_count": 0,
        "duration_range_seconds": None,
        "limiter": "candidate was not executed",
        "measurement": None,
        "execution": None,
        "retrieval": {"status": "NOT_RUN", "reason": "candidate was not executed"},
    }


def _safe_name(name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._")
    return safe or "candidate"


def _retrieval_not_run(reason: str) -> dict[str, object]:
    return {"status": "NOT_RUN", "reason": reason, "exact_match": None}


def _check_retrieval(
    adapter: CompressionAdapter,
    spec: CandidateSpec,
    result: CommandResult,
    baseline: bytes,
    work_dir: Path,
) -> dict[str, object]:
    if not spec.retrievable:
        return _retrieval_not_run("original retrieval is not declared by this candidate")
    if result.returncode != 0 or result.timed_out or result.output_capped:
        return _retrieval_not_run("candidate execution did not pass")
    if isinstance(adapter, CommandCompressionAdapter) and not spec.retrieve_command:
        return {
            "status": "INCONCLUSIVE",
            "reason": "retrieval command is not declared",
            "exact_match": None,
        }
    retrieve = getattr(adapter, "retrieve", None)
    if not callable(retrieve):
        return {
            "status": "INCONCLUSIVE",
            "reason": "retrieval adapter is unavailable",
            "exact_match": None,
        }
    try:
        recovered = retrieve(result.stdout, baseline, work_dir)
        if isinstance(recovered, CommandResult):
            if recovered.returncode != 0 or recovered.timed_out or recovered.output_capped:
                return {
                    "status": "FAIL",
                    "reason": "retrieval command failed",
                    "exact_match": False,
                }
            recovered_bytes = recovered.stdout
        elif isinstance(recovered, (bytes, bytearray)):
            recovered_bytes = bytes(recovered)
        else:
            return {
                "status": "INCONCLUSIVE",
                "reason": "retrieval returned an unknown type",
                "exact_match": None,
            }
    except PermissionError:
        return {
            "status": "INCONCLUSIVE",
            "reason": "PermissionError",
            "exact_match": None,
        }
    except Exception as exc:  # noqa: BLE001  # intentional best-effort guard; failure must not propagate
        return {
            "status": "FAIL",
            "reason": type(exc).__name__,
            "exact_match": False,
        }
    exact_match = recovered_bytes == baseline
    return {
        "status": "PASS" if exact_match else "FAIL",
        "reason": "" if exact_match else "recovered bytes differ from baseline",
        "exact_match": exact_match,
        "recovered_sha256": hashlib.sha256(recovered_bytes).hexdigest(),
    }


def run_candidate_audit(
    *,
    spec: CandidateSpec,
    baseline: bytes,
    adapter: CompressionAdapter,
    run_dir: Path,
) -> dict[str, object]:
    """Execute one candidate and return a JSON-safe audit entry.

    Exceptions are converted to explicit statuses.  Exception text and raw
    output are never copied into the report, avoiding accidental secret leaks.
    """

    if not spec.executable:
        return not_run_candidate(spec)
    baseline = bytes(baseline)
    work_dir = Path(run_dir) / "work" / _safe_name(spec.name)
    try:
        result = adapter.compress(baseline, work_dir)
        if not isinstance(result, CommandResult):
            raise TypeError("adapter must return CommandResult")
    except PermissionError:
        return {
            "candidate": spec.to_payload(),
            "status": "INCONCLUSIVE",
            "reason": "PermissionError",
            "next_step": spec.next_step,
            "run_count": 0,
            "duration_range_seconds": None,
            "limiter": "command did not produce a measurable result",
            "measurement": None,
            "execution": None,
            "retrieval": _retrieval_not_run("command was rejected"),
        }
    except Exception as exc:  # noqa: BLE001  # intentional best-effort guard; failure must not propagate
        return {
            "candidate": spec.to_payload(),
            "status": "FAIL",
            "reason": type(exc).__name__,
            "next_step": spec.next_step,
            "run_count": 0,
            "duration_range_seconds": None,
            "limiter": "command did not produce a measurable result",
            "measurement": None,
            "execution": None,
            "retrieval": _retrieval_not_run("command failed before measurement"),
        }

    measurement = measure_output(
        baseline,
        result.stdout,
        must_keep=spec.must_keep,
        exit_code=result.returncode,
        timed_out=result.timed_out,
        output_capped=result.output_capped,
        duration_seconds=result.duration_seconds,
    )
    retrieval = _check_retrieval(adapter, spec, result, baseline, work_dir)
    return {
        "candidate": spec.to_payload(),
        "status": measurement.status,
        "reason": ";".join(measurement.reasons),
        "next_step": spec.next_step,
        "run_count": 1,
        "duration_range_seconds": [result.duration_seconds, result.duration_seconds],
        "limiter": "single run; no run-to-run spread or performance claim",
        "baseline_sha256": hashlib.sha256(baseline).hexdigest(),
        "candidate_sha256": hashlib.sha256(result.stdout).hexdigest(),
        "measurement": measurement.to_payload(),
        "execution": result.to_payload(),
        "retrieval": retrieval,
    }


def build_report(run_id: str, candidates: list[dict[str, object]], mode: str) -> dict[str, object]:
    """Build the top-level evidence document and status summary."""

    summary = {status: 0 for status in _STATUSES}
    for candidate in candidates:
        status = str(candidate.get("status", "INCONCLUSIVE"))
        summary[status] = summary.get(status, 0) + 1
    return {
        "schema_version": "1",
        "run_id": run_id,
        "mode": mode,
        "created_at": datetime.now(UTC).isoformat(),
        "environment": {
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
        },
        "summary": summary,
        "performance_claim": False,
        "candidates": candidates,
    }


def _markdown(report: Mapping[str, object]) -> str:
    lines = [
        f"# Context compression audit: {report['run_id']}",
        "",
        f"Mode: `{report['mode']}`  ",
        f"Created: `{report['created_at']}`  ",
        "",
        "| Candidate | Status | Baseline bytes | Candidate bytes | Reduction % | Retrieval |",
        "|---|---|---:|---:|---:|---|",
    ]
    entries = report["candidates"]
    if not isinstance(entries, list):
        raise TypeError("audit report candidates must be a list")
    for entry in entries:
        candidate = entry["candidate"]
        measurement = entry.get("measurement")
        retrieval = entry.get("retrieval") or {}
        lines.append(
            "| {name} | {status} | {baseline} | {candidate_bytes} | {reduction} | {retrieval} |".format(
                name=str(candidate["name"]).replace("|", "\\|"),
                status=entry["status"],
                baseline=measurement["baseline_bytes"] if measurement else "-",
                candidate_bytes=measurement["candidate_bytes"] if measurement else "-",
                reduction=f"{measurement['reduction_percent']:.2f}" if measurement and measurement.get("reduction_percent") is not None else "-",
                retrieval=retrieval.get("status", "NOT_RUN"),
            )
        )
    lines.extend(["", "Raw output is referenced by local paths in JSON and is not embedded here.", ""])
    return "\n".join(lines)


def write_report(report: Mapping[str, object], output: Path) -> tuple[Path, Path]:
    """Write JSON and Markdown evidence without embedding raw output."""

    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    markdown = output.with_suffix(".md")
    markdown.write_text(_markdown(report), encoding="utf-8")
    return output, markdown
