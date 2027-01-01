# MDD_DESIGN_GUIDELINES (UTEP v1.0) — diagram/design discipline

Status: DESIGN_ONLY.

1. Every diagram cites the requirement IDs or implementation boundary it represents (MODEL_DRIVEN_DESIGN.md inventory).
2. State machines must enumerate terminal states and forbid silent transitions (execution states: C4_ARCHITECTURE.md L3).
3. DAGs must be validated acyclic by tooling before acceptance (TASK_DEPENDENCY_DAG.md checked by validate_package.py).
4. Mermaid is the diagram format; rendering is not machine-verified in this environment — flagged as a known limitation in CHECKPOINT.md, not claimed as verified.
5. Failure/recovery diagrams pair every failure state with a recovery action and evidence artifact (RECOVERY_AND_ROLLBACK.md).
6. No decorative models: a model that maps to nothing is deleted.

Acceptance: validate_package.py checks each design doc contains ≥1 mermaid block or an explicit "no diagrams needed" justification.