# TRACEABILITY_V11 — semantic coverage audit (Phase 9)

Matrices in this package: REQUIREMENT_TRACEABILITY_MATRIX.csv (33 rows; columns cover requirement → statement → domain model → architecture → contract → task → test → acceptance), ACCEPTANCE_MATRIX.csv (33 A-* rows), RISK_REGISTER.csv (8), DECISION_REGISTER.md (ADR-01..07 + OQ), kpi-register.yaml (UTEP-KPI-01..10), TASK_DEPENDENCY_DAG.md (T-01..T-15). Mission §9 asks for architecture/test/security/evidence traceability: these are **columns of the RTM** (architecture_ref, test_ref, acceptance_ref, evidence via ACC evidence_path_convention), not separate duplicate CSVs — duplication policy wins; this file records the semantic check.

## Semantic coverage findings (not mere ID presence)

1. Every RTM row resolves to ≥1 architecture_ref and ≥1 test_ref; validator v1.1 check 16 verifies each ref target file exists (semantic existence, not just ID appearance).
2. Security requirements (UTEP-R-SEC-01/02) map to A-SEC-01/02 → T-12 → THREAT_AUDIT_V11 controls; evidence conventions evidence/T-12-security, evidence/T-12-gates.
3. NFR requirements (12) each have an acceptance row; KPI actuals stay null while verification_status=NOT_RUN (validator-enforced), so target vs measured are never conflated.
4. Evidence traceability: ACC evidence_path_convention format `evidence/<task>-<slug>` validated by regex; directories do not exist yet (DESIGN_ONLY) — correctly labeled, not claimed.
5. Gap: statement_ref anchors point to PRD.md sections; anchor-level existence is not machine-checked (markdown anchors vary) — recorded as P3 limitation, file-level check enforced.

## DAG

T-01..T-15; edges from TASK_DEPENDENCY_DAG.md table; validator v1.1 checks unknown-node edges, missing dependencies, and acyclicity. Multi-task rows (T-09/T-10/T-11) supported.

## KPI register

10 entries; targets are targets; historical notes (KPI-05) explicitly labeled historical. semantic check: NOT_RUN ⇒ actual null.