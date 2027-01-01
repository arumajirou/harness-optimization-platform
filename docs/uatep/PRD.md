# PRD — Product Requirements Document (UTEP v1.0)

Status: DESIGN_ONLY. Requirement IDs are stable; changes go through DECISION_REGISTER.md.

## Personas

| Persona | Need |
|---|---|
| Agent operator | Every agent tool-call goes through one auditable path |
| Maintainer | KPI evidence with measurement method, not vibes |
| Security reviewer | Gates, denylists, audit logs, threat model |
| Agent developer | Stable contracts (API/CLI/hooks) to integrate against |

## Problem statement

Agent tool use is unenforced and unevidenced: wrong tools, duplicate commands, compressed output
hiding errors, unbounded retries, unverifiable "success". Existing repo assets (allowlists, evidence
ledgers, EXECUTION_POLICY) prove the pattern works for the optimizer platform; UTEP generalizes it
to all agents and all CLI tools.

## Product requirements

| ID | Requirement | Acceptance (summary) |
|---|---|---|
| UTEP-R-DIS-01 | Registry discovers installed executables with verified paths/versions | Registry entry per tool; `--version` probe evidence recorded; conflicts listed |
| UTEP-R-DIS-02 | Registry records capabilities per task class (see registry spec table) | Capability records match spec table; probes are execution-verified |
| UTEP-R-DIS-03 | Registry detects aliases and name collisions | Collision report generated; resolution is deterministic |
| UTEP-R-RT-01 | Router classifies task and selects tool deterministically | Same input → same selection; decision trace recorded |
| UTEP-R-RT-02 | Router applies fallback when preferred tool missing | Fallback chain per spec; fallback reason recorded |
| UTEP-R-RT-03 | Router never selects an unverified-capability tool for correctness-critical tasks | Capability check precedes selection |
| UTEP-R-EX-01 | Execution runs under policy (allow/deny, timeout, resource limits) | Policy violation blocks execution with evidence |
| UTEP-R-EX-02 | Every execution produces a structured Execution Result + Evidence Record | 100% coverage; hashes bound to output |
| UTEP-R-EX-03 | Timeouts/cancellation kill the whole process group | Zero surviving children after deadline |
| UTEP-R-EX-04 | Retries are bounded by explicit budget | Unbounded retries = 0 (KPI) |
| UTEP-R-AG-01 | Pre/post execution hooks defined for OpenCode, Hermes, Codex | Per-agent integration spec cites official mechanisms; unknown = marked unverified |
| UTEP-R-AG-02 | Mandatory enforcement vs advisory recommendation distinguished | Every integration control is labeled; advisory never counted as compliance |
| UTEP-R-AG-03 | Human approval gates for privileged operations | Gate blocks without approval evidence |
| UTEP-R-OP-01 | Command deduplication and SHA-bound result caching | Cache key binds command+environment SHA; eligible-hit KPI measurable |
| UTEP-R-OP-02 | DAG scheduling with bounded workers, single-writer policy | Dependency order preserved; no cycles accepted |
| UTEP-R-OP-03 | Compression never hides errors or failure details | Raw output preserved when required for verification |
| UTEP-R-SEC-01 | Injection prevention, path restrictions, env controls, secret redaction | Threat model controls mapped to gates |
| UTEP-R-SEC-02 | Failed security gate stops the affected execution path | Gate-failure evidence + no side effects |
| UTEP-R-Q-01 | Reproducible benchmark methodology (≥3 reps, median+variance, fixed SHA) | PERFORMANCE_ENGINEERING.md defines it; negative controls included |
| UTEP-R-Q-02 | KPI register with baseline/target/actual/measurement separated | Machine-readable schema; targets not reported as results |
| UTEP-R-Q-03 | Full traceability Requirement→…→Acceptance | RTM/acceptance matrices validated, 100% coverage |

## Releases

- v1.0: this specification package (documentation mission).
- Implementation phases: see IMPLEMENTATION_ROADMAP.md (Phase 0–13), each with exit conditions;
  documentation existence never completes a phase.

## Out of scope

Paid external calls, model downloads, GPU workloads, service restarts, dependency installs without
approval (inherited repository policy).