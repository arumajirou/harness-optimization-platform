# HEAD_RECONCILIATION — previous baseline vs latest origin/main (Phase 2)

Comparison: `f01b4f4` (v1.0 spec base) → `origin/main` = `a46bac6` at 2027-01-01T17:04+09:00. **41 commits** (the previously reported 43 is stale; corrected). Method: `git diff --name-only` + targeted `git show` of changed docs/modules. Classification per mission §4: Confirmed / Historical / Unverified / Assumption / Missing evidence.

## Confirmed facts (read from origin/main tree)

| Area | Evidence | Impact on UATEP v1.0 spec |
|---|---|---|
| Async DAG pipeline implemented | `src/optimizer_platform/modules/pipeline/` (models/scheduler/execution/telemetry/jobs), `docs/operations/ASYNC_PIPELINE.md`; Issue #53 acceptance matrix all "検証済み" (mock runtime) | UATEP DAG_SCHEDULER_SPECIFICATION / EXECUTION_ENGINE_SPECIFICATION must **reference this implementation as prior art**, not reinvent: DAG validation via graphlib, cpu≤8/gpu=1/writer=1 semaphores, BoundedExecution tool allowlist (refuses unknown/unavailable tools, no host downgrade), killpg+reap on timeout, atomic checkpoint + quarantine on resume |
| Tool allowlist enforcement exists | `modules/pipeline/execution.py` BoundedExecution; jobs.py submit-time permission validation (`ExecutionRefused`) | Validates UATEP ADR-01 (enforcement at single execution entrypoint, not prompts). UATEP router/registry specs should bind to this mechanism |
| 7-mode reasoning controller | `modules/reasoning` (PR #52), route_to_spec; thinking-depth plugin sole budget writer (source-guard test) | UATEP agent-integration spec: OpenCode plugin mechanism partially observed (config dir + plugins exist) but binary absent → still UNVERIFIED (RISK-01 stands) |
| Unified model gateway | `modules/model_gateway/`, `docs/integrations/UNIFIED_MODEL_GATEWAY.md`; llama-swap 19091, 114 models; hermes/dsh/opencode config leaders | UATEP config-contract docs must not duplicate gateway policies; link instead |
| Runtime security audit + tooling survey | `docs/operations/RUNTIME_SECURITY_AUDIT.md`, `SECURITY_TOOLING_SURVEY.md`, `ADAPTERS.md`, `QUALITY_ORCHESTRATION_ROLLOUT.md`, `REASONING_ROUTER.md` | UATEP SECURITY_ARCHITECTURE/THREAT_MODEL should cite these as repo-internal security baseline |
| registry/execution domain modules | `modules/registry/domain.py`, `modules/execution/domain.py` | UATEP domain model aligns; no contradiction found |
| CI/PR state | PRs #67/#66/#65/#59/#57 open; issues #62/#61/#60/#53/#38–33 open; latest CI success on benchmark branch | No duplicate Issue/PR created; UATEP remains docs-only branch |

## Historical facts (must not be presented as current)

- Serial 52.39 s / parallel 14.15 s / 660 passed / 2 skipped / ≈3.70x — historical measurement, not re-run here.
- RTK 93.6% token savings — token accounting only.
- sccache 1 hit/1 miss single experiment.

## Unverified claims / assumptions

- OpenCode enforcement: binary ABSENT on host; `~/.config/opencode/` (plugins, opencode.json 88.4K) exists → mechanism existence plausible, enforcement UNVERIFIED. No undocumented hooks assumed.
- Hermes/Codex pre/post hooks: official mechanism research pending (OQ-01); spec keeps PARTIALLY_ENFORCED/UNVERIFIED labels.
- Mermaid rendering: no compatible renderer in path → syntax not machine-validated (RISK-04).

## Superseding features (mission §4.7)

`modules/pipeline` + `modules/reasoning` + `modules/model_gateway` **supersede proposed greenfield design** for: DAG scheduling, bounded execution, tool allowlist enforcement, checkpoint/resume, budget routing. UATEP v1.1 repair policy: convert those spec sections to "bind-to-existing" contracts (Phase 11), keeping UATEP requirement IDs and acceptance criteria unchanged.

## Missing evidence

- No live OpenCode run, no GPU benchmark, no production enforcement test — all remain NOT_RUN by design (documentation-only mission).