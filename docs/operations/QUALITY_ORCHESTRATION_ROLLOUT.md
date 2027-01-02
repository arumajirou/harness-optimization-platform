# QUALITY_ORCHESTRATION_ROLLOUT — reusable template for other projects

Non-destructive: copy-what-you-need. Project-specific conventions always win;
this template never overrides an existing AGENTS.md/CLAUDE.md rule.

## What to copy
1. `Makefile` targets: doctor / test / lint / typecheck / security / check / evidence
   (adjust tool invocations to the target project's stack).
2. `scripts/quality/run_step.py` — timeout + exit-code + sha256 evidence wrapper (stack-agnostic).
3. `scripts/quality/check.py` + `baseline.json` — count-gate (optional).
4. `scripts/quality/fingerprint.py` — rule_id/file/fingerprint ledger (V2; adjust parsers).
5. `scripts/quality/writer_lock.py` — single-writer lock for shared configs (stack-agnostic).
6. `scripts/quality/doctor.sh` — environment preflight (edit tool list).

## Adaptation rules
- Keep: single evidence root, SHA256SUMS, rc propagation, timeout discipline, CPU cap, no GPU in quality jobs.
- Change freely: tool commands, baselines, directory layout, CI wiring.
- Never: weaken a project's existing policy files; delete existing baselines; fake tool coverage (probe → survey → wire, in that order).

## Suggested AGENTS.md addition (proposal only — do not edit existing AGENTS.md without approval)
```markdown
## Quality commands
- make doctor / test / lint / typecheck / security / check / evidence
- Evidence: var/quality/<run_id>/ with timestamped logs + SHA256SUMS
- Single writer for shared config; writer_lock.py for concurrent agents
- Exit code is authoritative; do not infer success from progress output
```

## Per-project checklist
- [ ] probe tools (gitleaks/semgrep/bandit/trivy/…) → record in survey doc
- [ ] build baseline (pytest/ruff/mypy counts + fingerprint ledger)
- [ ] wire Makefile targets + run_step timeout/exit discipline
- [ ] add writer lock for shared configs (pyproject/lockfiles/Makefile)
- [ ] CI parity proposal on feature branch; never dispatch without approval
