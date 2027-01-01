# KPI_SPECIFICATION (UTEP v1.0)

Status: DESIGN_ONLY. Targets below are **targets, not achieved results**. Machine-readable schema: `schemas/kpi-register.schema.json`. Register instance: `kpi-register.yaml` (baselines empty until Phase 11 measurement).

| KPI ID | Name | Target | Baseline | Measurement method | Sample requirement |
|---|---|---:|---|---|---|
| UTEP-KPI-01 | Correct tool selection | ≥95% | not measured | Sampled decisions vs registry preference table + expert review of decision traces | ≥100 decisions |
| UTEP-KPI-02 | Execution evidence coverage | 100% | not measured | governed executions with Evidence Record / total governed executions | every release |
| UTEP-KPI-03 | Duplicate command reduction | ≥80% | not measured | dedup hits / (dedup hits + unique misses) over window | ≥1k commands |
| UTEP-KPI-04 | Unnecessary shell calls | −50% | not measured | shell-class calls before/after router adoption, same workload | paired workload |
| UTEP-KPI-05 | Test execution time | −50% | historical only (52.39 s serial; 14.15 s xdist-4, ≈3.70x — Phase 0 evidence, not reproduced) | reproducible benchmark, ≥3 reps, median | fixed SHA |
| UTEP-KPI-06 | Eligible cache hit rate | ≥80% | not measured | hits / eligible (dedup-keyable, non-mutating) executions | ≥1k commands |
| UTEP-KPI-07 | False successful verification | 0 | not measured | independent re-verification of sampled PASS records | every release |
| UTEP-KPI-08 | Unbounded retries | 0 | not measured | retry-budget violations in execution log | every release |
| UTEP-KPI-09 | Unapproved privileged execution | 0 | not measured | approval-gate violations in audit log | every release |
| UTEP-KPI-10 | Requirements traceability | 100% | not measured | RTM validation (validate_package.py) | every doc change |

## Rules

1. Each record stores: baseline, target, actual, measurement_method, sample_count, verification_status — separately. A target never appears in `actual`.
2. Token savings and wall-clock savings are distinct KPI families; never substituted.
3. Negative controls: KPI-07 includes deliberately failing verifications that must be reported as failures.
4. Historical repo measurements (pytest 52.39 s / 14.15 s; RTK 93.6% tokens) are labeled historical and require reproduction before use as current baselines.