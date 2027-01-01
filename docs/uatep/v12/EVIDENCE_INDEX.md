# EVIDENCE_INDEX — UATEP v1.2 (regenerated at each checkpoint; hashes in SHA256SUMS)

| Evidence | Command | Exit | Result |
|---|---|---|---|
| T-V12-01 RED | `.venv/bin/python -m pytest tests/unit/modules/test_tool_enforcement_registry.py -q` | 2 (collection error) | module absent — expected RED |
| T-V12-01 GREEN | same | 0 | 5/5 passed |
| T-V12-02 RED | `.venv/bin/python -m pytest tests/unit/modules/test_tool_enforcement_router.py -q` | 2 (collection error) | expected RED |
| T-V12-02 GREEN | router+registry tests | 0 | 9/9 passed |
| T-V12-03 RED | evidence test | 2 (collection error) | expected RED |
| T-V12-03 GREEN | evidence test | 0 | 3/3 passed |
| T-V12-04 security pins | security test | 0 | 5/5 passed (regression pins on pre-existing defensive properties — honestly NOT RED-first) |
| validator v1.1 regression | `python3 docs/uatep/validation/validate_package.py` + negative_tests | 0 | see docs/uatep/evidence/VALIDATION_REPORT_V11.md |
| validator v1.2 | `python3 docs/uatep/validation/validate_v12.py [--selftest]` | 0 / 0 | 7/7 selftest incl. dag_checkpoint_mismatch (N-01) |
| Step 4 policy+adapter | `.venv/bin/python -m pytest tests/unit/modules/test_tool_enforcement_policy.py -q` | 0 | RED (collection error) → 7/7 GREEN; commit |
| N-02..N-06 remediation | `.venv/bin/python -m pytest tests/unit/modules/test_tool_enforcement_remediation.py -q` | 0 | RED (4-5 failed) → 6/6 GREEN |
| tool_enforcement all suites | registry+router+evidence+security+policy+remediation | 0 | 30/30 passed |
| judge round 1 | llm-reviewer hermes CLI one-shot (read-only copy @ e508e18, session proc_7a24441c4434) | 0 | PASS_WITH_FINDINGS N-01..N-06 — INDEPENDENT_REVIEW_V12.md (verbatim) |
| CPU benchmark T-V12-06 run1 | `python3 docs/uatep/v12/bench_router.py` @ d6abdb3-era tree | 0 | p50=0.3713 p95=0.7464 p99=1.5517 mean=0.4262 ms (200 bins, 1000 calls) |
| CPU benchmark repro (Step 6) | same @ db16bdf, Python 3.13.13 | 0 | p50=0.3438 p95=0.6732 p99=1.5990 mean=0.4055 ms — consistent within variance |
| full regression @ db16bdf | `.venv/bin/python -m pytest -q` | 0 | ~1,150 tests, 2 skipped, 0 failures |
| secret scan @ remediation | `gitleaks detect --no-git --source src/.../tool_enforcement` + `--source docs/uatep/v12` | 0 | 0 + 0 findings |

GPU benchmarks: NOT_RUN (approval gate). OpenCode live verification: BLOCKED (binary absent).