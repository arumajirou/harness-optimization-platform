# TEST_STRATEGY (UTEP v1.0)

Anchors: TDD_GUIDELINES.md, repo TDD A01–A15. Every row maps to requirement IDs; evidence paths per repo convention.

| Layer | Scope | Key tests (negative controls included) | Requirements |
|---|---|---|---|
| Unit (domain) | aggregates/invariants | I-DIS-1/2, I-RT-1/2, I-EX-1..4, I-EV-1, I-OP-1; each with a violating-input test | all DIS/RT/EX/EV |
| Contract | API/CLI | every endpoint + every exit code (0/2/3/4/5/6) with failing-path cases | API/CLI specs |
| Integration | router+policy+supervisor+evidence (SQLite temp files, repo pattern) | stale registry rejection; deny ⇒ no spawn; timeout ⇒ killpg zero children; cache miss on version change | EX-01/02/03, OP-01, DIS-05 |
| E2E | fake agent → governed execution → evidence → KPI report | happy path + policy-denied path + timeout path | EX, AG-02, Q |
| Concurrency/stress | DAG + single-writer | dependency order; makespan < sequential; writer contention; worker bounds | OP-02, NFR-03/07/11 |
| Fault injection | evidence write crash; chain break; cache poisoning; registry corruption | partial record never valid; chain verify detects; poisoning re-verified | NFR-04/12, OP-01 |
| Security gates | injection, path traversal, env controls, secret redaction, approval bypass | each gate has a bypass-attempt test that must fail closed | SEC-01/02, NFR-05/06 |
| Benchmark | KPI harness | negative control mandatory (failed verification must report failure) | Q-01/02 |
| Property-based | router determinism; cache key stability | random request generator, same-input same-output | RT-01, OP-01 |
| Mutation | deferred (NOT_RUN, labeled) | revisit Phase 13 | — |

Rules: failing-test evidence before implementation (RED); static analysis (ruff/mypy) every change; no evaluator/quality-floor optimization; independent acceptance re-runs on clean checkout.