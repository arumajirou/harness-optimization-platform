# UTEP — Universal Agent Tool Enforcement Platform: Specification Package v1.0

Documentation/specification mission. **No production implementation is authorized by this package.**

Scope: a complete, traceable, implementation-ready engineering specification enabling AI agents
(OpenCode, Hermes, Codex, compatible agents) to discover, select, execute, monitor, and verify
installed CLI tools, libraries, skills, and workflows with enforceable policy and evidence.

## Reading order

1. [PRODUCT_VISION.md](PRODUCT_VISION.md)
2. [PRD.md](PRD.md) → [SRS.md](SRS.md) → [NON_FUNCTIONAL_REQUIREMENTS.md](NON_FUNCTIONAL_REQUIREMENTS.md)
3. [DOMAIN_MODEL.md](DOMAIN_MODEL.md) / [DOMAIN_GLOSSARY.md](DOMAIN_GLOSSARY.md) / [BOUNDED_CONTEXTS.md](BOUNDED_CONTEXTS.md) / [CONTEXT_MAP.md](CONTEXT_MAP.md)
4. [SYSTEM_ARCHITECTURE.md](SYSTEM_ARCHITECTURE.md) / [C4_ARCHITECTURE.md](C4_ARCHITECTURE.md) / [DATA_MODEL.md](DATA_MODEL.md) / [API_SPECIFICATION.md](API_SPECIFICATION.md) / [CLI_SPECIFICATION.md](CLI_SPECIFICATION.md)
5. [TOOL_REGISTRY_SPECIFICATION.md](TOOL_REGISTRY_SPECIFICATION.md) / [COMMAND_ROUTER_SPECIFICATION.md](COMMAND_ROUTER_SPECIFICATION.md)
6. [AGENT_INTEGRATION_SPECIFICATION.md](AGENT_INTEGRATION_SPECIFICATION.md) / [HOOKS_AND_POLICY_SPECIFICATION.md](HOOKS_AND_POLICY_SPECIFICATION.md)
7. [EXECUTION_ENGINE_SPECIFICATION.md](EXECUTION_ENGINE_SPECIFICATION.md) / [OUTPUT_COMPRESSION_SPECIFICATION.md](OUTPUT_COMPRESSION_SPECIFICATION.md) / [CACHE_SPECIFICATION.md](CACHE_SPECIFICATION.md) / [DAG_SCHEDULER_SPECIFICATION.md](DAG_SCHEDULER_SPECIFICATION.md)
8. [TEST_STRATEGY.md](TEST_STRATEGY.md) / [PERFORMANCE_ENGINEERING.md](PERFORMANCE_ENGINEERING.md) / [SECURITY_ARCHITECTURE.md](SECURITY_ARCHITECTURE.md) / [THREAT_MODEL.md](THREAT_MODEL.md) / [FAILURE_MODE_ANALYSIS.md](FAILURE_MODE_ANALYSIS.md) / [RECOVERY_AND_ROLLBACK.md](RECOVERY_AND_ROLLBACK.md) / [OBSERVABILITY_SPECIFICATION.md](OBSERVABILITY_SPECIFICATION.md)
9. [IMPLEMENTATION_ROADMAP.md](IMPLEMENTATION_ROADMAP.md) / [TASK_DEPENDENCY_DAG.md](TASK_DEPENDENCY_DAG.md) / [TASK_PACKET_TEMPLATE.md](TASK_PACKET_TEMPLATE.md)
10. Registers: [REQUIREMENT_TRACEABILITY_MATRIX.csv](REQUIREMENT_TRACEABILITY_MATRIX.csv), [ACCEPTANCE_MATRIX.csv](ACCEPTANCE_MATRIX.csv), [RISK_REGISTER.csv](RISK_REGISTER.csv), [DECISION_REGISTER.md](DECISION_REGISTER.md), [KPI_SPECIFICATION.md](KPI_SPECIFICATION.md)
11. [CHECKPOINT.md](CHECKPOINT.md), [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md), [evidence/](evidence/)
12. v1.1 audit: [audit/](audit/) — [PHASE0_BASELINE_MANIFEST.md](audit/PHASE0_BASELINE_MANIFEST.md), [INVENTORY.md](audit/INVENTORY.md), [HEAD_RECONCILIATION.md](audit/HEAD_RECONCILIATION.md), [METHODOLOGY_MATRIX.md](audit/METHODOLOGY_MATRIX.md), [TOOL_INVENTORY.md](audit/TOOL_INVENTORY.md), [AGENT_ENFORCEMENT_V11.md](audit/AGENT_ENFORCEMENT_V11.md), [CACHE_AUDIT_V11.md](audit/CACHE_AUDIT_V11.md), [THREAT_AUDIT_V11.md](audit/THREAT_AUDIT_V11.md), [TRACEABILITY_V11.md](audit/TRACEABILITY_V11.md), [JUDGE_REPORT.md](audit/JUDGE_REPORT.md); final: [FINAL_AUDIT_REPORT.md](FINAL_AUDIT_REPORT.md)

## Methodology guideline documents

[DDD_GUIDELINES.md](DDD_GUIDELINES.md), [MDD_DEVELOPMENT_GUIDELINES.md](MDD_DEVELOPMENT_GUIDELINES.md),
[MDD_DESIGN_GUIDELINES.md](MDD_DESIGN_GUIDELINES.md), [TDD_GUIDELINES.md](TDD_GUIDELINES.md),
[SDD_GUIDELINES.md](SDD_GUIDELINES.md), [BDD_ATDD_GUIDELINES.md](BDD_ATDD_GUIDELINES.md),
[ADR_POLICY.md](ADR_POLICY.md), [MODEL_DRIVEN_DESIGN.md](MODEL_DRIVEN_DESIGN.md)

## Machine-readable artifacts

- `schemas/uatep-metamodel.schema.json` — canonical metamodel (JSON Schema)
- `schemas/kpi-register.schema.json` — KPI register schema
- `schemas/task-packet.schema.json` — task packet schema
- Schemas are validated by `validation/validate_package.py`.

## ID conventions

- Requirements: `UTEP-R-<AREA>-<NN>` (DIS/RT/EX/AG/OP/SEC/Q).
- Tasks: `UTEP-T-<NN>`; KPIs: `UTEP-KPI-<NN>`; risks: `UTEP-RISK-<NN>`; ADRs: `UTEP-ADR-<NN>`; evidence: `UTEP-EV-<NN>`.
- Traceability chain: Requirement → Domain Model → Architecture → API/CLI Contract → Task → Test → Evidence → Acceptance.

## Relationship to existing repository documents

This package does not duplicate the optimizer-platform documents. Overlap policy:

- Harness optimization (H01–H16), optimizer requirements (R01–R10), acceptance ledger: canonical in `docs/` and `catalog/` (see [evidence/PHASE0_BASELINE.md](evidence/PHASE0_BASELINE.md)).
- UTEP consumes them as upstream context (agent harness optimization is one Optimization Campaign consumer).
- Execution policy and safety gates align with `docs/implementation/EXECUTION_POLICY.md` and `docs/operations/APPROVAL_GATES.md`; UTEP adds enforceable hooks on top, never weakens them.

## Status labels

VERIFIED / PARTIALLY_VERIFIED / BLOCKED / FAILED / NOT_RUN / DESIGN_ONLY.
Documentation completion ≠ implementation completion. Current package status: see [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).