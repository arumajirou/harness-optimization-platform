# TDD_GUIDELINES (UTEP v1.0)

Status: DESIGN_ONLY. Extends repo `docs/implementation/TDD.md` (A01–A15). Test strategy detail: TEST_STRATEGY.md.

## Cycle (repo-standard, mandatory)

RED (failing test evidence) → GREEN (minimal implementation) → REFACTOR → static analysis (ruff/mypy) → regression evidence → independent acceptance.

## UTEP-specific rules

1. Invariant-first: each DOMAIN_MODEL invariant gets a negative test before implementation.
2. Contract tests pin API/CLI contracts (API_SPECIFICATION/CLI_SPECIFICATION) including every exit code.
3. Concurrency tests: timeout killpg zero-surviving-children; single-writer contention; worker-pool bounds (patterns proven in repo f01b4f4 / PR #64/#68 lineage).
4. Fault injection: evidence write crash, registry staleness, cache poisoning attempt, chain break.
5. Negative controls in benchmarks (PERFORMANCE_ENGINEERING.md) and verifier sampling (KPI-07).
6. Property-based candidates: router determinism (same input → same DecisionTrace), cache key collision resistance.
7. Mutation testing: out of scope for v1.0 spec; revisit in implementation Phase 13 if tooling budget allows (labeled NOT_RUN, not skipped silently).
8. Never optimize evaluators, hidden tests, quality floors, or operator policies (repo rule).

Evidence recording: executed checks + unresolved issues honestly, per repo AGENTS.md.