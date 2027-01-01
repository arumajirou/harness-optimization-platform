# NON_FUNCTIONAL_REQUIREMENTS (UTEP v1.0)

Status: DESIGN_ONLY. IDs stable: UTEP-R-NFR-<NN>.

| ID | Category | Requirement | Verification |
|---|---|---|---|
| UTEP-R-NFR-01 | Performance | Router decision (cache-warm registry) p50 < 50 ms, p95 < 200 ms on baseline host | Benchmark per PERFORMANCE_ENGINEERING.md |
| UTEP-R-NFR-02 | Performance | Execution overhead vs direct spawn ≤ 10% p50 for non-cached runs | Before/after benchmark, ≥3 reps |
| UTEP-R-NFR-03 | Reliability | Zero surviving child processes after timeout/deadline (killpg) | Concurrency/stress tests (pattern proven in repo f01b4f4) |
| UTEP-R-NFR-04 | Reliability | Evidence write is atomic; crash mid-write leaves no partial record treated as valid | Fault-injection tests |
| UTEP-R-NFR-05 | Security | No secret material in logs/evidence (redaction before persist) | Redaction tests + gitleaks-class scan |
| UTEP-R-NFR-06 | Security | Command injection: no shell interpolation of untrusted inputs unless policy class allows | Negative-control tests |
| UTEP-R-NFR-07 | Scalability | Single-writer execution queue sustains ≥ 60 governed commands/min on baseline host | Load benchmark |
| UTEP-R-NFR-08 | Maintainability | 100% requirements traceable (RTM validated); no duplicate requirement IDs | validate_package.py |
| UTEP-R-NFR-09 | Observability | Every execution emits structured event (JSONL) with correlation ID | Observability spec conformance test |
| UTEP-R-NFR-10 | Portability | Runs on Linux baseline host; Windows/WSL paths handled via configured search roots | Path tests |
| UTEP-R-NFR-11 | Compliance | GPU concurrency max 1; CPU concurrency max 8; repo writers max 1 (repository policy inherited) | Policy gate tests |
| UTEP-R-NFR-12 | Auditability | Evidence records hash-chained (prev-hash) to detect tampering | Chain verification test |

## Tradeoff rules

- Correctness > speed: fallback and compression choices must never degrade verification integrity.
- Token savings (RTK/TRS) are reported separately from wall-clock savings; neither is claimed from the other.