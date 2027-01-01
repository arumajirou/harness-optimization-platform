# IMPLEMENTATION_ROADMAP (UTEP v1.0)

Status: DESIGN_ONLY. Documentation existence never completes a phase (mission §10). Each phase lists objective / inputs / outputs / deps / task IDs / effort (S/M/L) / risks / tests / acceptance / evidence / exit conditions.

| Phase | Objective | Tasks | Deps | Effort | Key tests | Exit condition (evidence) |
|---|---|---|---|---|---|---|
| 0 | Baseline & evidence verification | T-01 | — | S | — | PHASE0_BASELINE.md + repo/GitHub state recorded (done: VERIFIED) |
| 1 | Requirements & domain modeling | T-02 | 0 | M | ID uniqueness | PRD/SRS/DOMAIN_MODEL accepted; RTM 100% (validate_package.py green) |
| 2 | Architecture & spec contracts | T-03 | 1 | M | schema validation | API/CLI contracts + schemas validated; ADRs registered |
| 3 | Tool Registry (implementation) | T-04 | 2 | L | probe/collision/staleness tests | registry scan E2E on baseline host; probe evidence stored |
| 4 | Universal Command Router | T-05 | 3 | L | determinism + fallback + stale-reject tests | DecisionTrace E2E; KPI-01 sampling method proven |
| 5 | Agent integrations | T-06, T-07 | 4 | L | adapter contract tests; opencode prerequisite verified or risk accepted | per-agent hook E2E; mandatory/advisory labels in evidence |
| 6 | Hooks & execution policies | T-08 | 5 | M | policy deny/approval/timeout tests | gate evidence; exit-code contract tests green |
| 7 | Structured output & compression | T-09 | 6 | M | error-hiding negative controls | RTK/TRS evaluation report (separate) with controls |
| 8 | Incremental verification & caching | T-10 | 6 | M | poisoning/version-invalidation tests | cache stats E2E; KPI-06 measurement method proven |
| 9 | Parallel execution & DAG scheduling | T-11 | 6 | M | cycle/order/makespan/writer tests | DAG E2E; single-writer stress green |
| 10 | Security & reliability | T-12 | 6 | L | all TM-xx control tests; fault injection | security gate suite green; chain verify job running |
| 11 | Benchmarking & optimization | T-13 | 7,8,9,10 | L | negative controls mandatory | KPI register actuals filled with measurement_method + sample counts |
| 12 | End-to-end integration | T-14 | 11 | M | full E2E (agent→evidence→KPI) | E2E evidence on fixed SHA |
| 13 | Independent acceptance & release readiness | T-15 | 12 | M | independent re-run; KPI-07 sampling | independent acceptance report; classification separates DOCUMENTATION status from IMPLEMENTATION status (never reported VERIFIED without independent acceptance) |

## Rules

- Risks per phase tracked in RISK_REGISTER.csv; blocked task ⇒ continue independent tasks (mission §14).
- No phase marked complete from documentation alone; each exit condition names executable evidence.
- Estimate letters are planning judgments (DESIGN_ONLY), not commitments.