# PHASE 1 — Recursive Specification Inventory (UATEP v1.1)

Scope: all files under `docs/uatep/` (55 SHA256-verified package files + validator + evidence). Inventory records purpose, status, dependencies, gaps. Document IDs follow the package convention (`UTEP-T-*`, `UTEP-KPI-*`, `UTEP-RISK-*`, `UTEP-ADR-*`, `UTEP-EV-*`; requirements `UTEP-R-<AREA>-<NN>`).

## Artifact classes

| Class | Files | Status | Notes / gaps |
|---|---|---|---|
| Product & requirements | PRODUCT_VISION, PRD, SRS, NON_FUNCTIONAL_REQUIREMENTS, KPI_SPECIFICATION | DESIGN_ONLY | PRD defines 21 `UTEP-R-*` IDs; NFR doc defines 12 `UTEP-R-NFR-*`; SRS expands as FR-1..FR-22 mapped to requirement groups |
| Domain & architecture | DOMAIN_MODEL, DOMAIN_GLOSSARY, BOUNDED_CONTEXTS, CONTEXT_MAP, SYSTEM_ARCHITECTURE, C4_ARCHITECTURE, MODEL_DRIVEN_DESIGN, DATA_MODEL, API_SPECIFICATION, CLI_SPECIFICATION | DESIGN_ONLY | Metamodel schema `schemas/uatep-metamodel.schema.json`; data contracts in DATA_MODEL + schemas |
| Methodologies | DDD_GUIDELINES, MDD_DEVELOPMENT_GUIDELINES, MDD_DESIGN_GUIDELINES, TDD_GUIDELINES, SDD_GUIDELINES, BDD_ATDD_GUIDELINES, ADR_POLICY | DESIGN_ONLY | v1.1 adds operational methodology matrix (audit/METHODOLOGY_MATRIX.md) |
| Execution & integration | TOOL_REGISTRY_SPECIFICATION, COMMAND_ROUTER_SPECIFICATION, AGENT_INTEGRATION_SPECIFICATION, HOOKS_AND_POLICY_SPECIFICATION, EXECUTION_ENGINE_SPECIFICATION, OUTPUT_COMPRESSION_SPECIFICATION, CACHE_SPECIFICATION, DAG_SCHEDULER_SPECIFICATION | DESIGN_ONLY | Overlap with origin/main `modules/pipeline` + `modules/reasoning` → see audit/HEAD_RECONCILIATION.md |
| Quality & security | TEST_STRATEGY, PERFORMANCE_ENGINEERING, SECURITY_ARCHITECTURE, THREAT_MODEL, FAILURE_MODE_ANALYSIS, RECOVERY_AND_ROLLBACK, OBSERVABILITY_SPECIFICATION | DESIGN_ONLY | v1.1 threat audit: audit/THREAT_AUDIT_V11.md |
| Project management | IMPLEMENTATION_ROADMAP, TASK_DEPENDENCY_DAG, TASK_PACKET_TEMPLATE, REQUIREMENT_TRACEABILITY_MATRIX.csv, ACCEPTANCE_MATRIX.csv, RISK_REGISTER.csv, DECISION_REGISTER.md, CHECKPOINT.md, IMPLEMENTATION_STATUS.md | DESIGN_ONLY | T-01..T-15; 33 acceptance IDs; 8 risks; ADR-01..07 |
| Machine-readable | schemas/*.schema.json (3), kpi-register.yaml, validation/validate_package.py | active | validator v1.1 (this mission) |
| Evidence | evidence/PHASE0_BASELINE.md, VALIDATION_REPORT.md, FINAL_REPORT.md, SHA256SUMS | v1.0 record | preserved; v1.1 evidence added under evidence/ and audit/ |

## Requirement / task / KPI counts (verified by grep, Phase 12 re-checks)

- Requirements: 33 in RTM = 21 PRD (`UTEP-R-{AG,DIS,EX,OP,Q,RT,SEC}-*`) + 12 NFR (`UTEP-R-NFR-01..12`).
- Tasks: T-01..T-15 (DAG + roadmap); acceptance: A-* 33 rows; risks: 8; KPIs: UTEP-KPI-01..04 (register has 4 semantic entries; validator expects 10 IDs — see JUDGE finding P2-02).
- ADRs: UTEP-ADR-01..07; open questions OQ-01, OQ-02.

## Contradictions / duplicates found (repaired in Phase 11)

1. `ACCEPTANCE_MATRIX.csv` rows 10 and 17 have 8 fields vs 7-field header (unquoted commas in `method`). Repaired by quoting; validator v1.1 adds field-count check.
2. Task ID style inconsistency: DAG/roadmap use `T-NN`, matrices use `UTEP-T-NN`. Kept (validator normalizes); recorded as P3.
3. Mission text says "55 SHA256-verified files"; package has 56 files incl. SHA256SUMS itself (55 hashed lines) — consistent, clarified here.
4. README status-label list includes DESIGN_ONLY beyond the mission's 5 classifications — kept for package-internal use; mission classifications used only in FINAL_AUDIT_REPORT.md.

No redundant documents created; all v1.1 material lives under `audit/` + validator, linking to canonical docs.