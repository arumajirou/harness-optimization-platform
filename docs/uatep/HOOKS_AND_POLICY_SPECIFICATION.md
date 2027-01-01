# HOOKS_AND_POLICY_SPECIFICATION (UTEP v1.0)

Requirement anchors: UTEP-R-EX-01, UTEP-R-AG-02/03, UTEP-R-SEC-02.

## 1. Hook lifecycle

```
pre-hook:  request normalized → policy evaluated → allow | deny | approval_required
           (deny/approval_required: no spawn, evidence recorded)
execution: supervisor runs under budget
post-hook: result + evidence seq delivered to agent; cache eligibility decided
```

## 2. Policy document (validated against schema at bootstrap; invalid ⇒ startup failure)

```yaml
policy_version: 1
defaults:
  timeout_ms: 120000
  cpu_concurrency_max: 8
  gpu_concurrency_max: 1        # repository policy
  repo_writers_max: 1
task_classes:
  python_test:   {allow: [pytest], timeout_ms: 600000, retries: 1, privileged: false}
  verification:  {allow: [sha256sum, pytest], correctness_critical: true, compress: false}
  secret_scan:   {allow: [gitleaks-class], correctness_critical: true, compress: false}
  destructive:   {privileged: true, approval_required: true}
denylist:
  - "rm -rf /"
  - "git push --force"
  - "curl | sh"
approval:
  store: local-file            # single-use, bound to request hash
```

## 3. Gate semantics

- Gates are fail-closed: a failed security/quality gate stops the affected execution path (UTEP-R-SEC-02) and records gate name + rule refs in evidence.
- Gates never retry implicitly. Timeout is never blindly resent (repo contract A06 alignment): timeout evidence is written first, retry decision recorded separately.

## 4. Output filtering policy

- Post-hook may deliver compressed summary (RTK/TRS class) but exit code, error status, and raw-output path are structurally preserved (OUTPUT_COMPRESSION_SPECIFICATION.md).

## 5. Audit

Every policy evaluation (allow/deny/blocked) appends an evidence record — 100% coverage target (KPI-02).