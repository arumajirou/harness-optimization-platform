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
| validator v1.2 | `python3 docs/uatep/validation/validate_v12.py [--selftest]` | recorded at checkpoint | see CHECKPOINT_V12.md |
| CPU benchmark T-V12-06 | `python3 docs/uatep/v12/bench_router.py` | recorded at checkpoint | router dispatch latency p50/p95, CPU-only |
| full regression | `.venv/bin/python -m pytest -q` | recorded at checkpoint | full suite on feature branch |
| secret scan | `gitleaks detect --no-git --source <changed>` | recorded at checkpoint | 0 findings required before push |

GPU benchmarks: NOT_RUN (approval gate). OpenCode live verification: BLOCKED (binary absent).