# METHODOLOGY_MATRIX — methodology → requirement → test (Phase 3)

Operational procedures + measurable acceptance criteria, per mission §5. "Repo impl" cites origin/main evidence where a methodology is already operationalized.

| Methodology | Use where | Operational procedure | Measurable acceptance | Mapped requirements | Repo impl evidence |
|---|---|---|---|---|---|
| DDD | bounded contexts, aggregates (Tool Registry, Execution Session, Evidence Record) | event-storming → context map → aggregate invariants encoded in domain modules | invariant violations rejected with typed errors; context map ↔ schema cross-check green | UTEP-R-DIS-*, UTEP-R-EX-* | `modules/pipeline/models.py` aggregates + state contract |
| MDD | metamodel + JSON Schemas | schema-first: edit schema → regenerate/validate instances → validator gate | `json.tool` + schema validation exit 0; drift test rejects stale instances | UTEP-R-Q-*, DATA_MODEL | `schemas/*.schema.json`, kpi-register.yaml |
| TDD | every UTEP task T-04..T-15 | RED evidence → minimal impl → GREEN → lint/type → regression | failing-test evidence file per task; coverage of negative controls | all | repo test suite (660 passed historical) |
| SDD | PRD/SRS/NFR + traceability | stable IDs; change propagates via RTM; validator reconciles IDs | RTM/PRD/NFR ID reconciliation exit 0 (validator check) | all 33 reqs | REQUIREMENT_TRACEABILITY_MATRIX.csv |
| BDD/ATDD | acceptance criteria phrasing | Given/When/Then in ACCEPTANCE_MATRIX `criterion`; scenario tests derive from them | every A-* row has ≥1 test_ref; scenario pass recorded | A-* | ACCEPTANCE_MATRIX.csv |
| FDD | feature-sized slices in roadmap | feature = task packet with acceptance; merge into TDD flow | no orphan features (every T-* maps to reqs) | T-01..T-15 | IMPLEMENTATION_ROADMAP.md |
| EDD (event-driven) | pipeline state transitions | domain events PENDING→…→SUCCEEDED with quarantine; budget writes single-owner | event order tests; duplicate-side-effect-zero on resume | UTEP-R-EX-03/04 | `modules/pipeline/telemetry.py`, ASYNC_PIPELINE.md |
| ADR | material decisions | DECISION_REGISTER + ADR_POLICY; superseded kept | every material change has ADR row | process | DECISION_REGISTER.md (ADR-01..07, +v1.1 rows) |
| CQRS | justified: evidence read path vs write path | separate query (evidence store reads) from command (execution append) | no read-path mutation tests | UTEP-R-Q-*, OBSERVABILITY | pipeline telemetry append-only |
| Hexagonal/Clean | module layout | domain independent of SDKs/persistence (AGENTS.md rule) | import-boundary lint/test | architecture | `modules/*/domain.py` separation |
| Formal methods | not adopted | — | — | — | rejected: cost > benefit for docs mission (complexity guard) |
| Mutation testing | deferred | — | revisit at T-13 | UTEP-R-Q-02 | ADR-06 (NOT_RUN, labeled) |
| PBT/MBT | property: DAG acyclicity, cache key determinism | hypothesis-style property tests in impl phase | property test suite green | UTEP-R-EX-*, CACHE | TEST_STRATEGY.md |

Complexity guard: methodologies not operationalized above are explicitly rejected with reason (formal methods; mutation deferred by ADR-06). No methodology names added without procedure + criterion.