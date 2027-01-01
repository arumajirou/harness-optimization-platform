# MDD_DEVELOPMENT_GUIDELINES (UTEP v1.0) — model-driven *development*

Status: DESIGN_ONLY. Model-design deliverables: MODEL_DRIVEN_DESIGN.md.

## Canonical metamodel

`schemas/uatep-metamodel.schema.json` (JSON Schema 2020-12) is canonical; Pydantic models are generated/hand-checked against it in implementation (boundary: generation only for schemas, never for domain logic).

## Rules

1. Single source: metamodel → JSON Schema files in `schemas/`; Pydantic mirrors must cite the schema file in docstring; drift is a contract-test failure.
2. Schema evolution: additive changes only within a version; breaking changes bump major and require a migration note in DECISION_REGISTER.md.
3. Code generation boundaries: schemas generate data-transfer contracts; domain aggregates stay hand-written (invariants must be readable).
4. Configuration generation: policy files and agent profiles validate against schemas at bootstrap; invalid config fails startup (fail-closed).
5. Model validation: every persisted record validates against schema before write; evidence writer rejects invalid payloads.
6. Version compatibility: readers reject records with newer major schema version.

Acceptance: validate_package.py checks schema well-formedness; contract tests (implementation phase) check Pydantic↔schema parity.