# TASK_DEPENDENCY_DAG (UTEP v1.0)

Status: DESIGN_ONLY. Validated acyclic by validation/validate_package.py.

```mermaid
flowchart TD
  T01[T-01 baseline] --> T02[T-02 req/domain]
  T02 --> T03[T-03 arch/contracts]
  T03 --> T04[T-04 registry]
  T04 --> T05[T-05 router]
  T05 --> T06[T-06 agent integrations]
  T05 --> T07[T-07 opencode prereq]
  T06 --> T08[T-08 hooks/policy]
  T08 --> T09[T-09 compression]
  T08 --> T10[T-10 cache]
  T08 --> T11[T-11 DAG scheduler]
  T09 --> T13[T-13 benchmarks]
  T10 --> T13
  T11 --> T13
  T08 --> T12[T-12 security]
  T12 --> T13
  T13 --> T14[T-14 E2E]
  T14 --> T15[T-15 independent acceptance]
```

| Task | Deps | Notes |
|---|---|---|
| T-01 | — | done (Phase 0 evidence) |
| T-02 | T-01 | docs |
| T-03 | T-02 | docs |
| T-04 | T-03 | impl Phase 3 |
| T-05 | T-04 | impl Phase 4 |
| T-06 | T-05 | impl Phase 5 (Hermes/Codex) |
| T-07 | T-05 | opencode binary prerequisite — needs approval (risk UTEP-RISK-03) |
| T-08 | T-06 | impl Phase 6 |
| T-09/T-10/T-11 | T-08 | Phases 7–9, parallelizable |
| T-12 | T-08 | Phase 10, parallelizable with 9–11 |
| T-13 | T-09,T-10,T-11,T-12 | Phase 11 |
| T-14 | T-13 | Phase 12 |
| T-15 | T-14 | Phase 13; independent actor required |

Cycle check: topological order exists (T-01→…→T-15); validator asserts.