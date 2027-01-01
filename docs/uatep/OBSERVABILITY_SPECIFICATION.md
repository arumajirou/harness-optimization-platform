# OBSERVABILITY_SPECIFICATION (UTEP v1.0)

Anchors: NFR-09, KPI register, evidence chain.

## 1. Structured events (JSONL)

Every governed execution emits events with: `ts, correlation_id, session_id, event_type, task_class, tool, exit_code?, latency_ms?, gate?, evidence_seq`.
Event types: route_decided, policy_evaluated, spawned, finished, timed_out, cancelled, cache_hit, cache_miss, gate_failed, chain_broken, approval_granted/denied.

## 2. Metrics (derived from events + evidence)

- KPI feed: selection correctness samples, evidence coverage ratio, dedup/cache rates, retry counts, approval violations, wall-clock vs token savings (separate series).
- Health: spawn failure rate, timeout rate, killpg verification failures, chain verification status, registry staleness age.

## 3. Logs

- Application logs separate from evidence; logs may compress/rotate (operator action); evidence never rotates automatically.
- Log compression must not remove exit codes or error digests (same rule as OUTPUT_COMPRESSION §1).

## 4. Tracing

- correlation_id links agent hook → route → policy → execution → evidence; DecisionTrace carries the same id.
- No external telemetry service in v1.0 (no paid calls); local files + query CLI (`evidence tail`, `kpi report`).

## 5. Alerting (design)

- Immediate alerts (local): chain break, zero-surviving-children violation, approval bypass attempt, gate failure on critical class. Alert = evidence record + console; delivery mechanism out of scope v1.0.