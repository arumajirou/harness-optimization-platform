# DATA_MODEL (UTEP v1.0)

Status: DESIGN_ONLY. Persistence: SQLite + append-only evidence files (repo convention). Schemas versioned; migration discipline per repo `migrations/`.

## Tables (logical)

### registry
| column | type | notes |
|---|---|---|
| tool_id | TEXT PK | stable id |
| name | TEXT | basename |
| resolved_path | TEXT | absolute, existence-checked |
| version | TEXT NULL | from probe |
| version_status | TEXT | verified/unverified |
| registry_hash | TEXT | stamp of source snapshot |
| probed_at | TEXT | ISO8601 |

### capability
(tool_id, task_class) PK; probe_status; probe_evidence_ref; probe_output_hash.

### collision
(name, path_a, path_b, resolution) — deterministic resolution recorded.

### execution_session
session_id PK; request_id; task_class; policy_verdict; state; spawned_at; deadline; retry_count; budget.

### execution_result
session_id PK/FK; exit_code; latency_ms; output_hash; raw_output_path; stdout_hash; stderr_hash.

### evidence (append-only)
seq INTEGER PK AUTOINCREMENT; prev_hash; record_hash; session_id; event_type; payload_json; redaction_class.
Invariant: seq N.prev_hash == record_hash of seq N−1 (chain verification job).

### cache_index
cache_key PK (sha256 of tool_version_hash + command + env_hash + cwd_hash); eligible_only=1; result_ref; created_at; ttl_expires.

### benchmark_record / verification_result / campaign
Per DOMAIN_MODEL.md aggregates; kpi_id FK to kpi-register.yaml entries.

### decision_trace
trace_id PK; request_id; registry_snapshot_hash; candidates_json; selected_tool; fallback_reason; created_at.

## Data flow

```mermaid
flowchart LR
  PROBE[Registry prober] --> REG[(registry+capability)]
  ROUTER[Router] --> DT[(decision_trace)]
  SUP[Supervisor] --> SES[(execution_session/result)]
  SUP --> EV[(evidence hash chain)]
  SES --> CIX[(cache_index)]
  EV --> BM[(benchmark/verification)]
```

## Retention

- Evidence: never deleted by the engine (append-only); external rotation is an operator action with approval.
- Cache: TTL-bounded; ineligible (mutating) classes never cached.
- Secrets: never persisted; redaction happens before write (NFR-05).