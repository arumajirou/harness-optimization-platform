# DAG_SCHEDULER_SPECIFICATION (UTEP v1.0)

Requirement anchors: UTEP-R-OP-02. Repo precedent: dependency-order async overlap tests (f01b4f4, makespan < sequential, span > 0).

## 1. Model

- Nodes: governed tasks (task_class + deps). Edges: strict precedence.
- Scheduler validates acyclicity at submit (cycle ⇒ reject with evidence, exit usage error).

## 2. Execution rules

1. Topological order with bounded workers (≤ CPU concurrency cap 8; NFR-11).
2. Single-writer policy: mutating task classes serialize (repo writers max 1).
3. Overlap: independent nodes may run concurrently; dependency order is never violated (test: makespan < sequential sum, dependency timestamps ordered).
4. Node failure ⇒ dependents skipped with `blocked_by_failure` evidence; no implicit retry beyond node budget.
5. Cancellation propagates: cancel ⇒ killpg per running node + dependent suppression.

## 3. Example DAG (acceptance fixture)

```mermaid
flowchart LR
  A[lint] --> C[test]
  B[typecheck] --> C
  C --> D[verify-evidence]
  A2[secret-scan] --> D
```

## 4. Negative controls

- Cyclic graph ⇒ rejection. Worker exhaustion ⇒ queue, not drop. Mutating pair ⇒ serialized timestamps.