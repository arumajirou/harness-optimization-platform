# Adaptive Executor (command execution subsystem)

Delivered on branch `feat/adaptive-executor` (base `226920d`). Mission:
"Autonomous Shell and Agent Execution Optimization" (2026-12-31).

## Layout

```
src/optimizer_platform/integrations/executors/
  backends.py           direct argv / non-login bash / clean bash (env -i +
                        controlled BASH_ENV) / login bash fallback / batch
  scheduler.py          dependency-aware, bounded dispatch (≤8), serialized
                        writers, SAFETY global stop, bounded retries,
                        timer-driven cancellation
  profiling.py          monotonic segments + correlation IDs, P50/P95,
                        failure rate, throughput, child RSS/CPU
  adaptive.py           backend choice, measured concurrency choice,
                        CorrectnessGate, seeded bounded search
  cache.py              read-only result cache (TTL + prefix invalidation)
  worker.py             persistent isolated Python worker (JSON-lines)
  adaptive_executor.py  facade wiring everything together
  consumers.py          opencode/hermes/codex/dsh detection + honest
                        BLOCKED classification + fallback plans
scripts/benchmark_adaptive_executor.py   phase A–D benchmark
tests/unit/integrations/executors/       118 tests (incl. 20 MCP contract)
```

## Hard rules enforced by tests

- A raw shell string is **never** reinterpreted as argv (`UnsupportedBackend`
  / facade up-front rejection). Structured argv is shlex-quoted on bash
  backends.
- Exit codes, cwd, stdin/stdout/stderr, timeouts and cancellation survive
  every backend; batch reports per-command exit codes and the worst code.
- `bash_nonlogin` strips inherited `BASH_ENV`; `bash_clean` runs under
  `env -i` with an explicit environment; `/etc/profile*`, `~/.bashrc`,
  `~/.profile` are never modified.
- Timeout kills the whole child process group (`start_new_session` +
  `killpg`); the worker pool reaps deterministically.
- Profiling records carry sizes and timings, never raw output — secrets
  cannot leak through profile artifacts. Bytes are never reported as tokens.
- Correctness precedes latency: `CorrectnessGate` rejects any candidate
  whose outputs, exit codes or cancellation behaviour differ from baseline.

## Measured performance (2026-12-31, this machine, /mnt/e repo)

Component-level only; **agent E2E = NOT_RUN** (needs a GPU/consumer window).
Evidence: `~/.local/state/adaptive-executor-20261231-094755/benchmark-adaptive-executor.json`.

- Phase A (median ms, 9 trials, randomized order, 0 correctness regressions):
  direct 1.4–17.4 vs non-login bash 2.4–17.1 vs login bash 63.6–84.6.
  Direct-vs-login speedup 27x (git_head) … 4.6x (python_import).
- Phase B (16 independent read-only tasks): concurrency medians
  1→104.0, 2→56.2, 4→35.6, 8→24.4 ms; `choose_concurrency` picks **8**
  from measurement (tails comparable). Selection is measured, not hardcoded.
- Phase C (8 small commands): batched 32.8 vs individual 33.7 ms →
  **1.03x, no meaningful win**; batching is only justified when shell
  semantics are required. Reported as a negative result, not claimed.
- Phase D (20 structured tasks): worker pool 14.4 vs 189.6 ms per-task
  spawn → **13.1x**.
- Consistency with the prior audit: login-bash overhead (~64–85 ms here)
  matches the 113.684 ms login figure from shell-rootcause evidence
  (different machine state, same order); non-login ~1.2–4.9 ms matches
  the 1.209 ms baseline.

## MCP server (stdio JSON-RPC) — live-verified schema

`src/optimizer_platform/integrations/executors/mcp_server.py` exposes two
tools over stdio JSON-RPC (protocol `2024-11-05`/`2025-03-26`). Schema
verified against the **live server** on 2026-12-31 (cycle J), not assumed:

- `adaptive_execute` — properties: `command` (argv array, required),
  `cwd` (string, **required**), `timeout_seconds` (number, optional).
  A raw shell string is rejected with `-32602`. Missing required
  parameters report `-32602` with an actionable message (never a
  `-32603` KeyError leak).
- `adaptive_batch` — properties: `tasks` (array of
  `{id, command, depends_on?, writer?}`, `id`+`command` required;
  required), `cwd` (string, **required**), `max_concurrency` (integer,
  optional; defaults to the policy bound ≤8). Dependency order is
  respected; writers serialize.

Timeout kills the whole child process group; after server shutdown no
orphan children remain (verified with `sleep 5` probe). Telemetry emits
one record per call (`consumer=mcp`) with correlation/trace IDs.

## Consumer integration status (honest)

| consumer | installed | shell-exec integration |
|---|---|---|
| opencode v2.6.5 | yes | BLOCKED — no verified native hook; external wrapper fallback |
| hermes v1.1.2 | yes | shell-exec BLOCKED for native tool override; MCP tools VERIFIED live (handshake/tools-list/execute/batch/timeout/error/cleanup); terminal provider plugin registered via CURRENT (non-deprecated) `register_terminal_environment_provider` at pinned `f152a407` |
| codex-cli 0.180.0 | yes | BLOCKED — no verified native hook |
| dsh 0.1.0-rc.7 | yes | BLOCKED — no verified native hook |

No third-party tree, config key or system shell was modified. When a
consumer exposes no supported integration point it stays BLOCKED; the
fallback plan is the `adaptive-executor` external wrapper.

## Reuse, not duplication

`LocalSandbox`/`LocalHarnessExecutor` (sandboxes/local*.py) are untouched;
this subsystem is additive and can be adopted by them later. PR #58
(gateway), #57, campaign branches are unrelated and preserved.

## Rollback

Branch-only delivery: `git checkout main` (or delete the branch) removes
everything; no service, config, shell profile or third-party state was
changed. Evidence lives outside the repo
(`~/.local/state/adaptive-executor-20261231-094755/`).

## Known limitations

- Worker pool is single-writer by design (serialized tasks); parallel
  structured work needs multiple pools.
- `bash_clean` controlled env must list every needed variable (env -i).
- No git-state caching by default (mutable state); `ResultCache` requires
  explicit `cache_key`/`mutating` discipline from callers.
- Optuna integration point exists (`search_policy` objective) but the
  optional extra is not required; bounded seeded search is the default.