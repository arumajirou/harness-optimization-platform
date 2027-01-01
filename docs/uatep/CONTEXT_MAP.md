# CONTEXT_MAP (UTEP v1.0)

Status: DESIGN_ONLY.

```mermaid
flowchart LR
  AG[Agent Adapters<br/>OpenCode/Hermes/Codex] -->|CommandRequest| RT[Routing]
  RT -->|DecisionTrace| EX[Execution]
  REG[Registry] -->|snapshot hash| RT
  EX -->|spawn/finish events| EV[Evidence]
  EV -->|EvidenceRecord| OP[Optimization]
  RT -->|DecisionTrace| OP
  POL[Policy Service] --> EX
  AP[Approval Store] --> POL
  UP[Optimizer Platform H01-H16] -.->|campaign consumer| OP
```

## Relationship patterns

| Pair | Pattern | Notes |
|---|---|---|
| Adapters → Routing | Customer/Supplier | adapters own translation; routing owns task classes |
| Routing ↔ Registry | Conformist (snapshot) | registry published hash-stamped; routing rejects stale |
| Execution → Evidence | Published Language | append-only events; evidence never mutates executions |
| Evidence → Optimization | Shared Kernel (record hashes only) | optimization reads hashes/verdicts, not raw output unless policy permits |
| Policy/Approval → Execution | Customer/Supplier | fail-closed |
| Optimizer Platform ↔ Optimization | anticorruption | H-campaigns consume UTEP KPIs; no vocabulary leakage |