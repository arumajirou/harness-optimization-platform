# SECURITY_TOOLING_SURVEY — probe 2027-01-01 (UTC, Phase 3.2 refresh)

Versions below were probed on the workstation on this date; nothing is assumed.

| Tool | Version | Install | Runnable | Offline | False-positive notes | Status |
|---|---|---|---|---|---|---|
| gitleaks | 8.30.1 | /usr/local/bin (native) | YES — `gitleaks detect --no-git` works | YES (rules bundled) | generic-api-key over-fires on fixtures; 5 historical findings reviewed as debt in baseline.json | ACTIVE (wired: check.py security step) |
| bandit | 1.8.0 | uv dev extra | YES — scope src+scripts | YES | B101 assert noise in tests → tests excluded from scope; HIGH/MEDIUM gated by fingerprint baseline | ACTIVE (wired: check.py bandit step) |
| pip-audit | 2.8.0 | uv dev extra | YES — `--skip-editable` (local editable pkg not on PyPI) | NO (OSV queries) | 7 transitive findings under semgrep 1.190.0; reviewed exceptions in baseline.json with GHSA+package+version+path and reassess_by | ACTIVE (wired: check.py pip_audit step) |
| semgrep | 1.190.0 | uv dev extra | YES — py3.13 compatible (`--version` probed) | rules local | 1.99.0 crashed on py3.13 → superseded | AVAILABLE, NOT wired (wiring rule below) |
| ruff | 0.17.8 | uv dev extra (declared P3.2-04) | YES | YES | — | ACTIVE (lint step) |
| mypy | 2.5.0 | uv dev extra (declared P3.2-04) | YES | YES | 62 existing debt in src | ACTIVE (typecheck step) |
| trivy | 0.52.2 | /snap/bin/trivy (snap) | version OK; scan BLOCKED — snap confinement prevents DB cache init | NO (needs DB download) | — | BLOCKED (non-snap install needs user decision) |

## make security / check coverage today
- check.py runs test / lint / typecheck / security(gitleaks) / bandit / pip_audit.
- Missing scanner ⇒ classification tool_unavailable ⇒ verdict BLOCKED (never PASS).
- semgrep intentionally NOT wired yet (available but no ruleset baseline exists).
- Wiring rule for future tools: probe → record version/status here → only then add to
  check.py STEPS/SECURITY_STEP_TOOL with availability gating.

## Review requirement (V2 Task 1, still in force)
Gitleaks findings are never auto-accepted: `scripts/quality/fingerprint.py compare`
always lists gitleaks fingerprints under `review_required` regardless of baseline match.

## pip-audit exception policy (Phase 3.1/3.2)
Exceptions live in scripts/quality/baseline.json `pip_audit_allow` and must carry
id, package, version, path, reviewed_at, reassess_by (valid ISO dates, ordered,
non-expired). Full identity is compared: GHSA + package + dependency path + exact
installed version. Expired or mismatched exceptions FAIL the gate. The seven
current exceptions (mcp 1.29.0 ×5, wcmatch 8.5.2 ×2 under semgrep 1.190.0 strict
pins) remain until independently reassessed by 2027-04-01.