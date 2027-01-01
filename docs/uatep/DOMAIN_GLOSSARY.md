# DOMAIN_GLOSSARY (UTEP v1.0)

Status: DESIGN_ONLY.

| Term | Definition |
|---|---|
| Tool | An installed executable known to the registry, with absolute resolved path and verified version where possible. |
| Capability | A (task_class, probe_status, evidence) tuple proving a tool performs a function correctly. |
| Task class | Category of work the router selects for (e.g., text_search, python_test, json_processing). |
| Agent Profile | Configuration describing one agent integration: enforcement points, hook mechanisms, policy overrides (never widen beyond base policy). |
| Command Request | Typed request to execute a task class with constraints (deadline, resources, workspace). |
| Execution Policy | Allowlist/denylist/approval/timeout/resource rules evaluated before spawn. |
| Decision Trace | Auditable record of router inputs, candidates, scores, selection, fallback reason. |
| Execution Session | Lifecycle object for one governed execution, with state machine. |
| Execution Result | Outcome: exit code, latency, output hash, raw-output reference. |
| Evidence Record | Append-only, hash-chained record bound to an execution. |
| Benchmark Record | Reproducible measurement for one KPI (reps, median, variance, SHA, negative control). |
| Verification Result | Independent re-verification of a sampled PASS; failure means false success (KPI-07). |
| Optimization Campaign | Grouping of benchmarks/verifications pursuing one KPI target. |
| Gate | Fail-closed checkpoint (security/quality) that stops the affected execution path on failure. |
| Approval | Human authorization artifact required for privileged operations; absence blocks execution. |
| Eligible (cache) | Non-mutating, dedup-keyable execution that may use SHA-bound cached results. |
| Single-writer | Policy limiting mutating task classes to one concurrent executor. |
| Mandatory control | Enforcement mechanism observable in evidence (counts toward compliance). |
| Advisory control | Prompt/doc guidance; explicitly never counted as compliance. |
| Stale registry | Registry document whose hash/mtime no longer matches source state; must be rejected by readers. |
| INCONCLUSIVE | Mandated outcome when cost is unknown or evidence insufficient (repo-wide rule). |