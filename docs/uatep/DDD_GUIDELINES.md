# DDD_GUIDELINES (UTEP v1.0)

Status: DESIGN_ONLY. Extends repo `docs/architecture/DDD.md` (event-sourced invariants, CAS, independent verifier). No duplication: this file adds UTEP-specific rules.

- Aggregates and invariants: see DOMAIN_MODEL.md. Invariants are enforced in domain code, never only in SQL.
- Domain events are the only cross-context write signal; repositories are interfaces in domain, implementations in infrastructure.
- Anti-corruption: agent vocabularies stop at adapters (BOUNDED_CONTEXTS.md rule 1).
- Event Storming output (candidates, this package): discover→probe→verify-capability; route→decide; policy→approve/spawn; record→evidence; measure→verify. Domain events named in DOMAIN_MODEL.md.
- CAS pattern: promotion of optimization candidates only via compare-and-swap on evidence hash, following repo convention; failed/uncertain ⇒ INCONCLUSIVE, never PASS.
- Testing: aggregate invariant tests are unit tests with no I/O; repository tests use SQLite in temp files (repo pattern).

Acceptance: every invariant in DOMAIN_MODEL.md has at least one named negative test in TEST_STRATEGY.md.