# Adaptive Executor Capability Matrix (2026-12-31)

Base revision: `226920d` (origin/main, PR #46 merge). Candidate branch: `feat/adaptive-executor`.
Evidence root: `~/.local/state/adaptive-executor-20261231-094755/`.
Prior evidence (SHA256-verified before reuse): shell-rootcause `1/1 OK`, fast-shell-acceptance `1/1 OK`,
shell-performance-audit + shell-deep-audit manifests OK (nested dirs).

| Capability | Existing implementation | Source path | Fixed revision | Test evidence | Missing requirements | Related issue/PR | Implementation decision |
|---|---|---|---|---|---|---|---|
| Direct argv execution (no shell) | `LocalSandbox.run` (shell=False, timeout, stdin=DEVNULL) | `src/optimizer_platform/integrations/sandboxes/local.py` | 226920d | `tests/unit/integrations/test_local_harness.py` | stdin passthrough, env control, cross-mode equality check | #10/#11 (merged) | Reuse `LocalSandbox` as the direct backend; do not fork |
| Non-login Bash backend | none | — | 226920d | — | `bash --norc --noprofile -c` backend, script quoting | — | New `integrations/executors/backends.py` |
| Clean Bash (controlled BASH_ENV) | none | — | 226920d | — | env-isolated launch + explicit BASH_ENV file | — | New backend descriptor |
| Login Bash compatibility fallback | none (docs only: SHELL_PERFORMANCE.md) | — | 226920d | — | fallback only when non-login breaks output/exit parity | — | New backend; selection rule in adaptive layer |
| Batched command execution | steps run as separate subprocesses | `sandboxes/local_harness.py` `_run_step` | 226920d | `test_local_extended_harness.py` | one-shell multi-command batch with per-command exit isolation | — | New `backends.batch` + scheduler grouping |
| Persistent Python worker | none (`supervisor_worker` = external argv processes, not a worker pool) | `local_harness.py` `_supervisor_worker_calls` | 226920d | `test_local_extended_harness.py` | bounded memory, health check, isolation, deterministic cleanup | — | New `executors/worker.py`; supervisor_worker untouched |
| Dependency-aware scheduling | `depends_on` + topological order (sequential/event-driven); **parallel mode ignores readiness gating** | `local_harness.py` `_run_steps`/`_topological_steps` | 226920d | `test_local_extended_harness.py` | parallel execution that respects deps, bounded queue, failure isolation, global safety stop | — | New `executors/scheduler.py`; harness parallel gap recorded, not silently changed |
| Concurrency bound / selection | hardcoded `min(8, len(specs))` ThreadPoolExecutor | `local_harness.py` L317/L632 | 226920d | — | measured selection over {1,2,4,8}, writer=1, GPU=0 (prohibited here) | — | New adaptive layer; harness constant kept for existing contracts |
| Timeouts / bounded retries | `SandboxRequest.timeout_seconds`; no retry policy in sandbox | `contracts/sandbox.py` | 226920d | `test_local_harness.py` | bounded retry with backoff, cancellation + child cleanup on timeout | — | Scheduler-level retry; subprocess group kill |
| Latency profiling (segments, P50/P95) | none in src (no metrics infra found) | — | 226920d | — | monotonic segment clocks, correlation IDs, P50/P95, RSS/CPU | — | New `executors/profiling.py`; reuse none (no OTel infra exists — recorded honestly) |
| Secret redaction | regex redaction in `local.py` + `modules/execution/memory.py` boundaries | both | 226920d | `test_local_harness.py` | redaction applied to new profiling records | — | Reuse patterns; new code imports them |
| Sandbox / permission enforcement | `_validate_surfaces`, `_validate_extended_commands`, workspace-relative path rules | `local_harness.py` | 226920d | `test_harness_capability_boundaries.py` | new backends must pass the same validators | — | Wire new backend argv through existing validators |
| Cache invalidation (mutable git state) | none | — | 226920d | — | no caching of mutable git state by default | — | Decision: no git-state cache in v1 (documented) |
| Optimization controller integration | Optuna Ask/Tell adapter + protected-context guards | `integrations/optimizers/optuna_adapter.py`, `optuna.py` | 226920d | `test_cli_optimizer_adapter.py` | executor-tuning objective with correctness constraints | — | Reuse `optuna_adapter` port; constrained search in adaptive layer |
| Consumer integration (OpenCode/Hermes/Codex/DSH) | none (gateway work covers model registration only, PR #58) | — | 226920d | — | capability detection + per-consumer fallback + BLOCKED classification | #58 | New `executors/consumers.py`; no third-party tree modification |
| Cross-mode output equality | none | — | 226920d | — | equality harness across backends for identical workloads | — | New verification tool + tests |

Duplication check: no existing module implements non-login bash, batching, worker pool, or executor profiling;
`local_harness.py` (975 L) is orchestrator-level and is reused, not replaced. PR #58 (gateway), #57, campaign
branches are untouched by this worktree.

Gap summary: 11 of 15 rows have no implementation; 4 exist and are reused/extended.