# DOMAIN_MODEL (UTEP v1.0)

Status: DESIGN_ONLY. Aligns with repo DDD convention (`docs/architecture/DDD.md`: domain events, invariants, CAS; immutable candidates; independent verifier).

## Domain vision

Make every governed agent tool execution **discoverable, selectable, enforceable, and evidenced** — with correctness never traded for speed.

## Ubiquitous language (core terms; full glossary in DOMAIN_GLOSSARY.md)

Tool, Capability, Agent Profile, Command Request, Execution Policy, Decision Trace,
Execution Session, Execution Result, Evidence Record, Benchmark Record, Verification Result,
Optimization Campaign, Gate, Approval.

## Bounded contexts

See BOUNDED_CONTEXTS.md / CONTEXT_MAP.md. Summary: Registry, Routing, Execution, Evidence, Optimization.

## Aggregates

### Tool Registry aggregate
- Root: `Tool` (id, name, resolved_path, version_status, version, capability_set, collision_flags).
- Value objects: `Capability` (task_class, probe_status, probe_evidence_ref), `VersionProbe`.
- Invariants:
  - I-DIS-1: a Tool cannot be selected for a task class unless the matching Capability probe_status = verified.
  - I-DIS-2: resolved_path must be absolute and exist at probe time; registry entries are hash-stamped (stale registry rejected).
- Domain events: `ToolDiscovered`, `CapabilityVerified`, `CollisionDetected`, `RegistryRefreshed`.

### Command Router aggregate
- Root: `DecisionTrace` (request_id, task_class, candidates_considered, scores, selected_tool, fallback_reason).
- Invariants:
  - I-RT-1: decision is a pure function of (registry snapshot hash, request, policy); same inputs → same output.
  - I-RT-2: selection of an unverified-capability tool for a correctness-critical class is impossible (typestate + policy check).
- Events: `RouteDecided`, `FallbackApplied`.

### Execution aggregate
- Roots: `ExecutionSession` (session_id, request_id, policy_verdict, state machine) and `ExecutionResult` (exit_code, latency, output_hash, raw_output_ref).
- Value objects: `PolicyVerdict` (allow/deny/blocked_approval, rule_refs), `ResourceBudget`.
- State machine: `submitted → policy_checked → spawned → (running → finished|timeout) → recorded`; `policy_denied` and `approval_blocked` are terminal.
- Invariants:
  - I-EX-1: no spawn before policy verdict allow.
  - I-EX-2: timeout ⇒ killpg; session terminal state requires zero-surviving-children check.
  - I-EX-3: retry count ≤ task-class budget; each retry appends a Decision Record.
  - I-EX-4: single-writer for mutating task classes.
- Events: `ExecutionSpawned`, `ExecutionFinished`, `ExecutionTimedOut`, `PolicyDenied`.

### Evidence aggregate
- Root: `EvidenceRecord` (seq, prev_hash, record_hash, execution_ref, redacted_env, verdicts).
- Invariant: I-EV-1: hash chain unbroken; any break invalidates the record set for verification.
- Events: `EvidenceAppended`, `ChainBrokenDetected`.

### Optimization aggregate
- Root: `BenchmarkRecord` (kpi_id, repetitions, median, variance, source_sha, negative_control_result) and `VerificationResult` (independent re-check of sampled PASS).
- Invariant: I-OP-1: a BenchmarkRecord with a failed/absent negative control cannot contribute to KPI actuals.
- Events: `BenchmarkCompleted`, `VerificationSampled`.

## Domain services

- `CapabilityProbingService` (execution-verified probes), `RoutingService` (deterministic selection),
  `PolicyService` (allow/deny/approval evaluation), `EvidenceService` (append + chain),
  `CacheService` (SHA-bound keys), `DagSchedulerService` (topological, bounded).

## Repositories (interfaces; domain independent of persistence)

`ToolRegistryRepository`, `ExecutionSessionRepository`, `EvidenceRepository` (append-only),
`BenchmarkRepository`, `CacheIndexRepository`. Implementation: SQLite + file evidence store (repo convention).

## Anti-corruption layers

- Agent adapters (OpenCode/Hermes/Codex) translate agent-specific hook payloads into `CommandRequest` — agent vocabulary never leaks into the domain.
- RTK/TRS compression adapters sit behind an output-adapter port; raw output preserved per policy.
- Optimizer-platform harness optimization (H01–H16) is an upstream consumer; UTEP does not import its vocabulary beyond explicit contract references.

## Optimization Campaign (cross-context)

An `OptimizationCampaign` groups Benchmarks + VerificationResults for one KPI objective; it consumes DecisionTraces and EvidenceRecords, never mutates them. Promotion of any candidate follows the repo rule: paired outcomes + cost must both pass; otherwise INCONCLUSIVE.