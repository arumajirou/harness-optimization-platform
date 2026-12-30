"""Campaign matrix domain: enumeration, classification, deadline, aggregation.

Pure logic only: no subprocess, no filesystem, no GPU. The worker supplies
parsed router YAML and engine evidence; this module decides what counts.
"""

from __future__ import annotations

from dataclasses import dataclass

import yaml

PLANNED = "PLANNED"
ATTEMPTED = "ATTEMPTED"
PASSED = "PASSED"
PARTIAL = "PARTIAL"
FAILED = "FAILED"
BLOCKED = "BLOCKED"
TIMED_OUT = "TIMED_OUT"
NOT_EXECUTED = "NOT_EXECUTED"

JA_LABELS = {
    PASSED: "検証済み",
    PARTIAL: "部分検証済み",
    ATTEMPTED: "部分検証済み",
    BLOCKED: "保留・阻害",
    FAILED: "失敗",
    TIMED_OUT: "失敗",
    PLANNED: "未実行",
    NOT_EXECUTED: "未実行",
}

CONTEXTS = (131072, 196608, 262144, 524288)
_SUFFIX = {131072: "128k", 196608: "192k", 262144: "256k", 524288: "512k"}
SUFFIX_CTX = {v: k for k, v in _SUFFIX.items()}

FAMILIES = {
    "swift": {
        "normal_prefix": "swift-qwen4-35b-a3b-nvfp4-basalt",
        "all_prefix": "swift-all-adapters",
        "selected_prefix": "swift-selected",
        "profiles": (
            "jafix",
            "langleak",
            "efficient",
            "harness",
            "balanced",
            "langlock",
        ),
    },
    "muse": {
        "normal_prefix": "muse-glimmer-1.5-30b-stq3.00bpw-basalt",
        "all_prefix": "muse-all-adapters",
        "selected_prefix": "muse-selected",
        "profiles": (
            "hermes",
            "pi-v4",
            "crowbe",
            "crowbe-v2",
            "coder",
            "japanese",
            "balanced",
            "terminal",
        ),
    },
}

# Base-only families: the model exists in the router catalog, but no adapter
# ecosystem is registered for it. Their entries are base contexts only, and
# adapter requests for them are UNSUPPORTED, never merely UNTESTED.
NANO_FAMILIES = {
    "nano": {
        "base_prefix": "nemo",
    },
}

ADAPTER_UNSUPPORTED = "UNSUPPORTED"
ADAPTER_UNTESTED = "UNTESTED"


def adapter_status(family: str) -> str:
    """Unsupported (no adapter ecosystem) vs untested (adapters exist, unverified)."""
    if family in NANO_FAMILIES:
        return ADAPTER_UNSUPPORTED
    if family not in FAMILIES:
        raise ValueError(f"unknown family: {family!r}")
    return ADAPTER_UNTESTED


@dataclass(frozen=True)
class MatrixEntry:
    config_id: str
    family: str
    variant: str  # normal | all | selected
    profile: str  # "" for normal/all
    context: int
    cmd: str
    port: int | None = None
    registered: bool = True


def _services(text: str) -> dict:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ValueError(f"router YAML does not parse: {exc}") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("models"), dict):
        raise ValueError("router YAML has no models mapping")
    return doc["models"]


def _entry(
    name: str, spec: dict, family: str, variant: str, profile: str
) -> MatrixEntry:
    cmd = str((spec or {}).get("cmd", ""))
    ctx = SUFFIX_CTX.get(name.rsplit("-", 1)[1])
    if ctx is None:
        raise ValueError(f"{name}: unrecognized context suffix")
    proxy = str((spec or {}).get("proxy", ""))
    port = None
    if ":" in proxy:
        tail = proxy.rsplit(":", 1)[1]
        port = int(tail) if tail.isdigit() else None
    if not cmd:
        # Registered name without a launch command: not executable, recorded as-is.
        return MatrixEntry(
            name, family, variant, profile, ctx, "", port, registered=False
        )
    return MatrixEntry(name, family, variant, profile, ctx, cmd, port)


def enumerate_matrix(services: dict[str, str]) -> list[MatrixEntry]:
    """Enumerate the expected configurations from real router YAML text.

    Families are enumerated when their router text is provided: Swift and
    Muse contribute the classic 72 (normal/all/selected per context); the
    Nano family contributes its base contexts only (no adapter ecosystem).
    A mission-expected configuration whose registration is absent is returned
    with ``registered=False`` and an empty command: it is BLOCKED, never
    invented. Malformed YAML still raises.
    """
    out: list[MatrixEntry] = []
    expected_total = 0
    for family, spec in FAMILIES.items():
        if family not in services:
            continue
        wanted: list[tuple[str, str, str]] = []
        for ctx in CONTEXTS:
            wanted.append((f"{spec['normal_prefix']}-{_SUFFIX[ctx]}", "normal", ""))
            wanted.append((f"{spec['all_prefix']}-{_SUFFIX[ctx]}", "all", ""))
        for profile in spec["profiles"]:
            for ctx in CONTEXTS:
                wanted.append(
                    (
                        f"{spec['selected_prefix']}-{profile}-{_SUFFIX[ctx]}",
                        "selected",
                        profile,
                    )
                )
        expected_total += len(wanted)
        out.extend(_entries(_services(services[family]), wanted, family))
    for nano_family, nano_spec in NANO_FAMILIES.items():
        if nano_family not in services:
            continue
        wanted = [(f"{nano_spec['base_prefix']}-{_SUFFIX[ctx]}", "base", "")
                  for ctx in CONTEXTS]
        expected_total += len(wanted)
        out.extend(_entries(_services(services[nano_family]), wanted, nano_family))
    if len(out) != expected_total:
        raise ValueError(
            f"expected {expected_total} configurations, got {len(out)}")
    return out


def _entries(models: dict, wanted: list[tuple[str, str, str]],
             family: str) -> list[MatrixEntry]:
    out: list[MatrixEntry] = []
    for name, variant, profile in wanted:
        if name in models:
            out.append(_entry(name, models[name], family, variant, profile))
        else:
            out.append(
                MatrixEntry(
                    name,
                    family,
                    variant,
                    profile,
                    SUFFIX_CTX[name.rsplit("-", 1)[1]],
                    "",
                    None,
                    registered=False,
                )
            )
    return out


class Deadline:
    """One global budget. Retries never extend it."""

    def __init__(
        self, started_at: float, budget_seconds: float, reserve_seconds: float = 0.0
    ):
        self.started_at = started_at
        self.budget_seconds = float(budget_seconds)
        self.reserve_seconds = float(reserve_seconds)
        self.retries = 0

    def note_retry(self, now: float) -> None:
        self.retries += 1

    def elapsed(self, now: float) -> float:
        return max(0.0, now - self.started_at)

    def remaining(self, now: float) -> float:
        return max(0.0, self.budget_seconds - self.elapsed(now))

    def expired(self, now: float) -> bool:
        return self.elapsed(now) >= self.budget_seconds

    def work_cutoff(self, now: float) -> bool:
        """True when no new configuration may start (reserve for restoration)."""
        return self.elapsed(now) >= self.budget_seconds - self.reserve_seconds


def matrix_status(entry: MatrixEntry) -> str:
    """Initial status: unregistered configs are BLOCKED from the start."""
    return BLOCKED if not entry.registered else PLANNED


def parse_model_arg(cmd: str) -> str | None:
    """The --model value of a direct serve command, else None (config-file entry)."""
    parts = cmd.split()
    for i, token in enumerate(parts):
        if token == "--model" and i + 1 < len(parts):
            return parts[i + 1]
    return None


def substitute_port(cmd: str, port: int, old_port: int | None = None) -> str:
    """Replace ${PORT} (and optionally the entry's fixed port token) with the worker's port."""
    import re

    out = cmd.replace("${PORT}", str(port))
    if old_port is not None:
        out = re.sub(rf"(?<![\d.]){old_port}(?![\d.])", str(port), out)
    return out


def progress_lines(state: dict) -> list[str]:
    """Japanese progress block from RUN_STATE-like fields; missing values stay unknown."""

    def fmt(key, suffix=""):
        value = state.get(key)
        return "不明" if value is None else f"{value}{suffix}"

    return [
        f"経過時間: {fmt('elapsed_min', '分')}",
        f"残り時間: {fmt('remaining_min', '分')}",
        f"現在モデル: {fmt('current_model')}",
        f"現在ベンチマーク: {fmt('current_benchmark')}",
        f"現在コンテキスト: {fmt('current_context')}",
        f"完了設定: {fmt('completed')}/{fmt('total')}",
        f"サンプル数: {fmt('samples')}",
        f"前回進捗差分: {fmt('delta_pct', '%')}",
        f"停滞/停止: {fmt('stalled', '')}",
        f"TPS: {fmt('decode_tps')}",
        f"GPU使用率: {fmt('gpu_util', '%')}",
        f"VRAM: {fmt('vram_mib', ' MiB')}",
        f"消費電力: {fmt('power_w', ' W')}",
        f"ドラフト受理率: {fmt('draft_acceptance')}",
    ]


def classify_load(
    *,
    expected_adapters: tuple[str, ...],
    loaded_adapters: tuple[str, ...],
    rank_total: int | None,
    rank_limit: int | None,
    spec_offered: int | None,
    spec_enabled: bool,
    context_requested: int,
    context_loaded: int | None,
) -> tuple[str, ...]:
    """Reasons a loaded service may not stand for its configuration. Empty = clean."""
    reasons: list[str] = []
    if rank_limit is not None and rank_total is not None and rank_total > rank_limit:
        reasons.append(f"rank_total={rank_total} exceeds engine limit {rank_limit}")
    if tuple(loaded_adapters) != tuple(expected_adapters):
        missing = set(expected_adapters) - set(loaded_adapters)
        extra = set(loaded_adapters) - set(expected_adapters)
        if missing or extra:
            reasons.append(
                f"adapter set differs (missing={sorted(missing)}, extra={sorted(extra)})"
            )
    if not spec_enabled:
        reasons.append(
            "speculative decoding not enabled (spec=0 fallback is forbidden)"
        )
    if context_loaded != context_requested:
        reasons.append(
            f"context reduced: requested {context_requested}, loaded {context_loaded}"
        )
    return tuple(reasons)


def classify_dataset(available: bool) -> tuple[str, ...]:
    return () if available else ("dataset not available locally",)


# ------------------------------------------------------------------ recovery (R03/R04/R07/R10/R11)

_TRANSIENT_MARKERS = (
    "gpu not free",
    "gpu busy",
    "probe inference failed",
    "deadline",
    "service did not become healthy",
    "client time limit",
    "stop signal",
    "lease busy",
    "lease held",
    "work cutoff",
)
_PERMANENT_MARKERS = (
    "registration not found",
    "missing files",
    "rank_total",
    "exceeds engine limit",
    "speculative decoding cannot be enabled",
    "adapter aliases not served",
    "context reduced",
    "sibling",
    "dataset not available",
    "no initial model",
    "config drift",
    "ownership",
    "refuse",
)


def classify_blocked_reason(reasons) -> str:
    """Transient reasons are worth bounded retries; permanent ones are not.

    Unknown reasons classify as permanent: never burn retries on them.
    """
    text = " ".join(str(r).lower() for r in (reasons or ()))
    if text.startswith("campaign abort"):
        return (
            "transient"  # contention for the host says nothing about this configuration
        )
    if any(m in text for m in _PERMANENT_MARKERS):
        return "permanent"
    if any(m in text for m in _TRANSIENT_MARKERS):
        return "transient"
    return "permanent"


def resume_action(rec: dict) -> str:
    """Resume decision for one previous record: keep verified/permanent, retry the rest."""
    status = rec.get("status")
    if status in (PASSED, PARTIAL):
        return "keep"
    if status == BLOCKED:
        return (
            "retry"
            if classify_blocked_reason(rec.get("reasons") or ()) == "transient"
            else "keep"
        )
    return "retry"  # FAILED / TIMED_OUT / NOT_EXECUTED / ATTEMPTED / PLANNED


def _reuse_problem(
    record: dict, fingerprint: dict, task_names: list[str]
) -> str | None:
    """Why this attempt cannot stand for a new measurement, or None."""
    if resume_action(record) == "retry":
        return f"status {record.get('status')} is retried"
    recorded = record.get("fingerprint")
    if not recorded:
        return "no fingerprint"
    changed = sorted(
        k
        for k in fingerprint.keys() | recorded.keys()
        if fingerprint.get(k) != recorded.get(k)
    )
    if changed:
        return f"fingerprint differs: {', '.join(changed)}"
    if record.get("status") == BLOCKED:
        return None
    tasks = {
        t.get("task"): t for t in (record.get("screening") or {}).get("tasks") or []
    }
    missing = [n for n in task_names if tasks.get(n, {}).get("passed") is None]
    if missing:
        return f"incomplete tasks: {missing}"
    errors = [n for n in task_names if tasks[n].get("error")]
    return f"task errors: {errors}" if errors else None


def select_reusable(
    records: list[dict], fingerprint_of, task_names: list[str]
) -> tuple[dict, dict]:
    """Split earlier attempts into {config_id: reusable record} and {config_id: rejection reason}.

    The newest valid attempt wins; a later failure does not invalidate it.
    """
    by_config: dict[str, list[dict]] = {}
    for record in records:
        by_config.setdefault(str(record.get("config_id")), []).append(record)
    reusable, rejected = {}, {}
    for cid, attempts in by_config.items():
        fingerprint = fingerprint_of(cid)
        problems = [
            (_reuse_problem(r, fingerprint, task_names), r) for r in reversed(attempts)
        ]
        valid = next((r for problem, r in problems if problem is None), None)
        if valid is not None:
            reusable[cid] = valid
        else:
            rejected[cid] = str(problems[0][0])
    return reusable, rejected


def dedupe_latest(records: list[dict]) -> list[dict]:
    """One row per config_id, the latest record winning; history stays in the append-only file."""
    latest: dict[str, dict] = {}
    order: list[str] = []
    for rec in records:
        cid = str(rec.get("config_id"))
        if cid not in latest:
            order.append(cid)
        latest[cid] = rec
    return [latest[cid] for cid in order]


def stop_phase_outcome(stopped: bool) -> str:
    """R03: a failed planned stop aborts the campaign before SCREENING."""
    return "CONTINUE" if stopped else "ABORT"


def gpu_ownership_action(
    *, owned_by_campaign: bool = False, unknown: bool = False
) -> str:
    """R03/R05: shared GPU ownership failure stops the entire campaign. UNKNOWN is never FREE."""
    return "PROCEED" if (owned_by_campaign and not unknown) else "ABORT"


def gpu_wait_action(
    *, retries_used: int, remaining_s: float, deadline_remaining_s: float
) -> str:
    """R04: bounded GPU waits. Max two retries; never wait longer than the deadline affords."""
    if retries_used >= 2:
        return "ABORT"
    if remaining_s > deadline_remaining_s:
        return "ABORT"
    return "WAIT"


def no_progress_stall(consecutive: int, limit: int = 3) -> bool:
    """Stop after three consecutive configurations without verified progress."""
    return consecutive >= limit


def fair_order(entries: list) -> list:
    """Round-robin across families so one family cannot consume the whole budget.

    Input is expected pre-sorted within each family; family membership order
    is stable (first-seen family first).
    """
    buckets: dict[str, list] = {}
    for e in entries:
        buckets.setdefault(e.family, []).append(e)
    out: list = []
    while any(buckets.values()):
        for fam in list(buckets):
            if buckets[fam]:
                out.append(buckets[fam].pop(0))
    return out


def watchdog_identity_matches(captured: dict | None, current: dict | None) -> bool:
    """R07: pid + starttime + cmdline marker + cgroup must all match.

    A port alone is never an identity: PID reuse changes starttime, an
    unrelated process changes cmdline/cgroup.
    """
    if not captured or not current:
        return False
    for key in ("pid", "starttime", "cmdline_marker", "cgroup"):
        if captured.get(key) != current.get(key):
            return False
    return True


_MUTABLE_TELEMETRY = frozenset(
    {
        "RUN_STATE.json",
        "progress.txt",
        "status.txt",
        "stage.txt",
        "worker.log",
        "run-latest.txt",
        "benchmark_summary.json",
        "ranking.csv",
        "restore_standalone.log",
    }
)


def is_immutable_evidence(name: str) -> bool:
    """R11: mutable live telemetry is never hashed as evidence; SHA256SUMS excludes itself."""
    if name == "SHA256SUMS":
        return False
    if name in _MUTABLE_TELEMETRY:
        return False
    if ".tmp" in name:
        return False
    return True


def verify_evidence(hashes: dict[str, str], reader) -> list[str]:
    """Names whose current hash differs from (or is missing vs) the recorded hash."""
    bad = []
    for name, recorded in hashes.items():
        current = reader(name)
        if current is None or current != recorded:
            bad.append(name)
    return bad


def clamp_timeout(requested: float, remaining_s: float, floor: float = 1.0) -> float:
    """R09: clamp every subprocess/HTTP timeout to the remaining budget; never negative."""
    if remaining_s <= 0:
        return floor
    return max(floor, min(requested, remaining_s))


def acceptance_gate_decision(
    *, stop_ok: bool, records: list[dict], restore_ok: bool
) -> str:
    """Phase-4 gates: one Swift + one Muse config attempted, positive draft evidence,
    verified restoration. Any failure means the full campaign does not proceed."""
    if not stop_ok:
        return "ABORT"
    families = {r.get("family") for r in records}
    if not {"swift", "muse"} <= families:
        return "ABORT"
    if not any((r.get("draft") or {}).get("drafts_offered", 0) > 0 for r in records):
        return "ABORT"
    if not restore_ok:
        return "ABORT"
    return "PROCEED"


def classify_run(
    *,
    status: str,
    load_reasons: tuple[str, ...] = (),
    dataset_reasons: tuple[str, ...] = (),
    timed_out: bool = False,
) -> str:
    """Map evidence to a single campaign status."""
    if load_reasons or dataset_reasons:
        return BLOCKED
    if timed_out:
        return TIMED_OUT
    if status == "passed":
        return PASSED
    if status == "partial":
        return PARTIAL
    return FAILED


def aggregate(records: list[dict]) -> dict:
    """Status counts and per-family completion; nothing is invented."""
    counts: dict[str, int] = {}
    by_family: dict[str, dict[str, int]] = {}
    for rec in records:
        st = rec.get("status", NOT_EXECUTED)
        counts[st] = counts.get(st, 0) + 1
        fam = by_family.setdefault(rec.get("family", "?"), {})
        fam[st] = fam.get(st, 0) + 1
    total = len(records)
    done = sum(v for k, v in counts.items() if k in (PASSED, PARTIAL))
    return {
        "records": total,
        "counts": counts,
        "by_family": by_family,
        "completed": done,
        "completion_pct": round(100.0 * done / total, 1) if total else 0.0,
        "labels": {k: JA_LABELS.get(k, k) for k in counts},
    }


def ranking_rows(records: list[dict]) -> list[dict]:
    """One row per record with a screening score, best first; ties by config_id."""
    rows = [
        {
            "config_id": r.get("config_id"),
            "family": r.get("family"),
            "variant": r.get("variant"),
            "context": r.get("context"),
            "status": r.get("status", NOT_EXECUTED),
            "score": r.get("score"),
            "accuracy": r.get("accuracy"),
            "decode_tps": r.get("decode_tps"),
            "ttft_s": r.get("ttft_s"),
            "draft_acceptance": r.get("draft_acceptance"),
            "tokens_per_joule": r.get("tokens_per_joule"),
        }
        for r in records
        if r.get("score") is not None
    ]
    rows.sort(key=lambda x: (-x["score"], str(x["config_id"])))
    return rows
