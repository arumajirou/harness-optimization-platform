# MODEL_DRIVEN_DESIGN (UTEP v1.0) — "MDD" model-design deliverables

Status: DESIGN_ONLY. Development-side guidelines live in MDD_DEVELOPMENT_GUIDELINES.md.

## Diagram inventory (each maps to a concrete boundary)

| Model | Artifact | Corresponds to |
|---|---|---|
| C4 L1–L3 | C4_ARCHITECTURE.md | system context / containers / execution states |
| Component diagram | SYSTEM_ARCHITECTURE.md §Runtime components | module boundaries |
| Sequence: governed execution | below | adapter→router→policy→supervisor→evidence |
| Execution state machine | C4_ARCHITECTURE.md L3 | ExecutionSession aggregate |
| Data flow | DATA_MODEL.md | stores and writers |
| Execution DAG example | DAG_SCHEDULER_SPECIFICATION.md | scheduler invariants |
| Failure/recovery states | RECOVERY_AND_ROLLBACK.md | checkpoint/rollback design |

## Sequence — governed execution

```mermaid
sequenceDiagram
  participant A as Agent (hook)
  participant R as Router
  participant P as Policy
  participant S as Supervisor
  participant E as Evidence
  A->>R: CommandRequest(task_class, constraints)
  R->>R: registry snapshot check (reject stale)
  R-->>A: DecisionTrace(selected tool, fallback?)
  R->>P: evaluate(policy, request)
  alt denied / approval required
    P-->>A: PolicyVerdict(blocked) + Evidence
  else allowed
    P->>S: spawn(process_group, budget)
    S-->>E: ExecutionResult(exit, latency, hashes)
    S->>S: deadline → killpg → zero-children check
  end
```

## UML class summary (domain)

Tool 1—* Capability; DecisionTrace *—1 CommandRequest; ExecutionSession 1—1 ExecutionResult;
ExecutionSession 1—* EvidenceRecord; BenchmarkRecord *—1 OptimizationCampaign; VerificationResult *—1 BenchmarkRecord.
Full class diagrams deferred to implementation (each will cite the invariant it enforces).

## Rule

Every model in this package references a requirement ID or an implementation boundary; models without either are removed, not decorated.