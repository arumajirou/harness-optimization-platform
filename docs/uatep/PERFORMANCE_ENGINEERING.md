# PERFORMANCE_ENGINEERING (UTEP v1.0)

Anchors: UTEP-R-Q-01, KPI_SPECIFICATION.md.

## Methodology (reproducible, mandatory)

1. Fixed environment: baseline host recorded (Phase 0 evidence); no concurrent heavy workloads; GPU off during CPU benchmarks unless the benchmark targets GPU policy.
2. Fixed source SHA: every BenchmarkRecord stores source_sha; results from different SHAs never compared directly.
3. Repetitions: ≥3; report median and variance (min/max as supplement).
4. Before/after: paired workload runs on the same SHA where possible; otherwise identical workload definition recorded.
5. Negative controls: every benchmark includes a control that must fail (e.g., a deliberately broken run must be reported as failure; a cache-poisoned replay must be rejected). A benchmark whose control passes suspiciously is quarantined.
6. Independent validation: results re-checked by a second run actor/script; author-only results are PARTIALLY_VERIFIED at best.

## Metrics (measured, separated)

- Command latency, agent tool-call latency, process startup time (wall-clock).
- Output byte reduction, token reduction (token accounting — never equated to wall-clock).
- Test execution time; parallel speedup (xdist precedent: historical 3.70x, not reproduced here).
- Cache hit rate + invalidation correctness tests.
- CPU/memory utilization; failure rate; retry overhead.

## Reporting

BenchmarkRecord fields per DATA_MODEL.md; KPI actuals updated only from records with passing negative controls (I-OP-1). Token savings and wall-clock savings are separate report families (KPI rules §2).