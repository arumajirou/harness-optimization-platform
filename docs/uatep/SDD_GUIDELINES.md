# SDD_GUIDELINES (UTEP v1.0) — specification-driven development

Status: DESIGN_ONLY.

1. Stable IDs: every requirement/task/KPI/risk/ADR has an immutable ID; renumbering is forbidden, retirement marks `status=retired` with reason.
2. Traceability chain (mandatory): Requirement → Domain Model → Architecture → API/CLI Contract → Task Packet → Test → Evidence → Acceptance. Gaps fail validate_package.py.
3. Change management: requirement changes require a DECISION_REGISTER entry (old value, new value, reason, affected IDs); matrices regenerated, never hand-edited.
4. Versioning: package version in README + CHECKPOINT; breaking spec changes bump major.
5. Contracts are testable: every API/CLI contract clause maps to a contract test in TEST_STRATEGY.md.
6. Documents merge, don't multiply: overlapping content goes to the canonical doc; others link.

Acceptance: RTM and ACCEPTANCE_MATRIX validate at 100% requirement coverage with unique IDs.