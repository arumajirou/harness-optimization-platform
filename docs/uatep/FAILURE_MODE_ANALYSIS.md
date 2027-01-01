# FAILURE_MODE_ANALYSIS (UTEP v1.0)

Anchors: EXECUTION_ENGINE, CACHE, DAG specs. FMEA style: mode → effect → cause → detection → mitigation. Severity 1–5 (5 worst); RPN = S×O×D (ordered estimates, labeled as design estimates, not measurements).

| ID | Failure mode | Effect | Cause | Detection | Mitigation | S | O | D |
|---|---|---|---|---|---|---|---|---|
| F-01 | Timeout leaves children alive | resource leak, false busy | no killpg | zero-children check fails | killpg + verification gate (repo pattern f01b4f4) | 4 | 2 | 1 |
| F-02 | Evidence write crash mid-record | partial record treated as valid | non-atomic write | schema/chain validation | atomic append + chain verify job | 4 | 2 | 2 |
| F-03 | Stale registry used for routing | wrong/unverified tool selected | snapshot not hash-checked | routing error exit 6 | hash-stamp + reject (I-DIS-2) | 3 | 3 | 1 |
| F-04 | Cache serves stale result after tool upgrade | wrong output accepted | key missing version hash | re-verification fails | version-bound keys + critical re-verify | 5 | 2 | 2 |
| F-05 | Compressed output hides failure | agent believes success | compression drops stderr/exit | exit-code mismatch test | structural preservation rule (OP-03) | 5 | 2 | 1 |
| F-06 | DAG cycle accepted | deadlock | no validation | submit-time check | acyclicity gate | 3 | 1 | 1 |
| F-07 | Unbounded retry loop | resource exhaustion | missing budget | KPI-08 monitor | session budget counter (I-EX-3) | 4 | 2 | 1 |
| F-08 | Approval bypass | privileged op without human | artifact reuse | gate evidence check | single-use hash-bound approvals | 5 | 1 | 2 |
| F-09 | Secret in evidence log | leakage | env not redacted | secret scan gate | redaction-before-persist | 5 | 2 | 2 |
| F-10 | Single-writer violated | data corruption on shared state | contention bug | writer lock test | repo_writers_max=1 gate | 5 | 2 | 2 |

Top RPN: F-04/F-08/F-09/F-10 — all covered by named negative tests in TEST_STRATEGY.md. Estimates are design judgments; update with measured detection rates after implementation (marked then).