# VALIDATION_REPORT_V11 — UATEP v1.1 verification evidence (Phase 12)

Run: 2027-01-01 ~17:08 JST, worktree `/mnt/e/env/harness/worktrees/uatep-spec-20270101`, CPU-only, no GPU workload, canonical checkout untouched.

## Commands, exit codes, results

| # | Command (cwd=docs/uatep) | Exit | Result |
|---|---|---|---|
| 1 | `python3 validation/validate_package.py` | 0 | VALIDATION PASSED (checks 1–20: recursive links, schemas+draft, KPI semantics via PyYAML, requirement/task reconciliation, DAG edges+acyclicity, CSV integrity, acceptance coverage, cross-doc refs, SHA256SUMS integrity, status enums, claim scan; Mermaid explicit SKIPPED — no renderer, RISK-04) |
| 2 | `python3 validation/negative_tests.py` | 0 | NEGATIVE TESTS: PASSED — 11 injections (broken_link, duplicate_requirement_id, missing_requirement, dag_cycle, missing_dependency, invalid_kpi_record, kpi_actual_nonnull, hash_mismatch, bad_status_label, unsupported_claim, csv_field_count) each exit≠0 with expected message + positive control exit 0 |
| 3 | `gitleaks detect --no-git --source . --report-format json --report-path /tmp/gitleaks-uatep.json` | 0 | no leaks found; findings: 0 |
| 4 | `find . -type f ! -name SHA256SUMS -print0 \| sort -z \| xargs -0 sha256sum > SHA256SUMS` | 0 | 67 hashed files regenerated after final edits |
| 5 | JSON schemas: `python3 -m json.tool schemas/*.schema.json` | 0 | (re-checked; well-formed) |

## Validator iteration log (honest record)

- v1.1 first run FAILED on 4 real defects found by the new checks (README link to not-yet-written FINAL_AUDIT_REPORT.md; 2 ACC evidence-path convention violations; 1 roadmap claim-scan hit) → all repaired in package.
- dag_cycle negative case initially exposed a RecursionError in cycle detection (infinite recursion on cyclic input) → fixed (state==1 early return); case now PASS.
- Final state: validator exit 0, negative tests 12/12 PASS.

## Git diff inspection

- Changed paths restricted to `docs/uatep/**` on branch `docs/uatep-spec-20270101`; no source, no main, no CI config changes. Verified via `git status --porcelain` before commit.

## Package state

- 68 files total (67 SHA256-hashed + SHA256SUMS itself).
- Requirements 33 / tasks 15 / acceptance 33 / risks 8 / KPI 10 / ADR 10 (independently re-derivable via grep/csv).