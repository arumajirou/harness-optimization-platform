# API_SPECIFICATION (UTEP v1.0)

Status: DESIGN_ONLY. Loopback-only HTTP service (127.0.0.1), JSON, single writer. Versioned `/v1`.

## Conventions

- All responses include `request_id`, `trace_id`.
- All mutating endpoints require policy verdict; blocked ⇒ HTTP 403 with `PolicyVerdict` body (never silently retried).
- Errors are structured: `{error: {code, message, gate?}}`; gate failures name the failed gate (fail-closed).
- No endpoint triggers paid calls, model downloads, GPU work, service restarts, or dependency installs.

## Endpoints

| Method | Path | Purpose | Requirement |
|---|---|---|---|
| GET | /v1/registry | registry snapshot (hash-stamped; 409 if stale requested) | UTEP-R-DIS-01/02/05 |
| GET | /v1/registry/collisions | collision report | UTEP-R-DIS-03 |
| POST | /v1/route | CommandRequest → DecisionTrace (no execution) | UTEP-R-RT-01/02 |
| POST | /v1/execute | governed execution (policy → spawn → evidence) | UTEP-R-EX-01/02 |
| GET | /v1/executions/{id} | session state + result | UTEP-R-EX-02 |
| POST | /v1/executions/{id}/cancel | cancel + killpg | UTEP-R-EX-03 |
| GET | /v1/evidence?from_seq=N | hash-chained evidence stream | UTEP-R-EX-02, NFR-12 |
| POST | /v1/approvals/{id}/grant | human approval artifact (privileged ops) | UTEP-R-AG-03 |
| POST | /v1/benchmarks | register BenchmarkRecord | UTEP-R-Q-01 |
| GET | /v1/kpis | KPI register (targets/actuals separated) | UTEP-R-Q-02 |

## POST /v1/execute — contract

Request: `{task_class, command_hint?, args?, cwd, constraints:{deadline_ms?, resource_class?}, agent_profile}`.
Response 200: `{session_id, exit_code, latency_ms, output_hash, raw_output_path|null, cache_hit, evidence_seq}`.
Response 403: `{error:{code:"policy_denied", gate}, verdict:{rule_refs}}`.
Response 408: timeout with killpg confirmation `{zero_surviving_children:true}`.

## Hook receiver API (agent side)

`POST /v1/hooks/{agent}/pre` and `/post` — adapters post normalized payloads (see AGENT_INTEGRATION_SPECIFICATION.md); receiver rejects unknown agent_profile (404) and unverified hook mechanisms are disabled by default (fail-closed).