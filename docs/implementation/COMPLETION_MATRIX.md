# Requirement-to-evidence matrix

Verified through 2026-12-28 (Task 15 ledger/matrix pass; 2026-12-27 full re-verification below). `implemented` means code exists; `verified` means the cited test or execution passed; `complete (local scope)` means verified within the approved local acceptance scope only. `blocked` and `deferred` items are not completed. Fake/mock evidence is distinguished from live upstream validation.

読み方: 本 matrix は 2026-12-27 再検証で更新。41項目（R/H/A）の現行詳細は `docs/integrations/REMAINING_STATUS.md`、OSS アダプター状況は `catalog/oss_adapters.yaml` と `docs/integrations/OSS_ADAPTER_STATUS.md`、機械可読集計は acceptance ledger `catalog/acceptance_ledger.yaml`（Task 9 で新設済み、Task 15 で全エントリ充足）を正とする。

機械可読の受入 status 参照: `catalog/acceptance_ledger.yaml`（CLI: `PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main acceptance status`、2026-12-28 実測 exit 0 — RHA 41/42・OSS 2/8・release 8/33・83 entries、skip≠PASS）。

基準差異の注記: 本 matrix の H01/H04/H08/H12/H13/H15/H16・R02/R10・A07/A14 の "partial" は **full scope 基準**、`docs/integrations/REMAINING_STATUS.md` の "complete" は **承認済み local 受入基準**（live/container 項目は NOT_RUN と明記）による。両基準は併存し、矛盾しない。

## R requirements

| ID | Status | Evidence |
|---|---|---|
| R01 | implemented / verified for fake, local and loopback mock HTTP; live external API deferred | `integrations/fakes.py`, `integrations/sandboxes/local.py`, `integrations/models/model_runner.py`, `tests/e2e/test_executable_cli.py` |
| R02 | partial | Immutable complete-config candidates and H surface fields exist, but not every H surface has an executor/optimizer/evaluation path. `contracts/candidate.py`, `contracts/harness.py`, `tests/unit/modules/test_harness_contracts.py` |
| R03 | implemented / verified for an allowlisted local workspace; container/VM profiles deferred | `integrations/sandboxes/local.py`, `tests/unit/integrations/test_local_harness.py`, `tests/unit/integrations/test_harness_execution.py` |
| R04 | implemented / verified for paired gates; authorized live A15 remains | `modules/evaluation/domain.py`, `tests/unit/modules/test_paired_evaluation.py`, `tests/integration/test_executable_experiment.py` |
| R05 | implemented / verified for explicit cost coverage and mock usage; live price validation remains | `contracts/execution.py`, `integrations/models/openai_compatible.py`, `tests/integration/test_contract_roundtrip.py` |
| R06 | implemented / verified | CAS promotion in `modules/registry/domain.py`, real-path test `tests/integration/test_executable_experiment.py` |
| R07 | implemented / verified | Rollback and crash recovery in `tests/integration/test_executable_experiment.py`, `tests/integration/test_executable_recovery.py` |
| R08 | implemented / verified | Restart without duplicate execution in `tests/integration/test_executable_experiment.py`, `tests/integration/test_executable_recovery.py` |
| R09 | implemented / verified | Atomic reservations and durable execution intents in `infrastructure/persistence/sqlite_store.py`, `tests/unit/modules/test_execution_intent.py` |
| R10 | partial | Candidate/task/environment/verifier/cost/event records exist; full model/tool provenance and external artifact store remain incomplete. `contracts/events.py`, `infrastructure/persistence/sqlite_store.py` |

## H01–H16

| ID | Status | Evidence / remaining distinction |
|---|---|---|
| H01 | partial / verified for task limit and order selection | `_tasks_for_config` in `bootstrap/experiment_runner.py`, `tests/unit/modules/test_executable_tasks.py`; granularity-change mapping and independent improvement evaluation remain |
| H02 | complete (local scope) | Supervisor/Worker delegation in order with per-role costs: `tests/unit/integrations/test_local_extended_harness.py:73` |
| H03 | complete (local scope) | Planning/failure-replan call accounting; no timeout retry: `tests/unit/integrations/test_local_extended_harness.py:112` |
| H04 | partial / verified for allowlist and allowed_tools enforcement | `tests/unit/integrations/test_harness_capability_boundaries.py`, `tests/unit/integrations/test_harness_execution.py`; priority-based tool selection remains partial |
| H05 | implemented / verified for known nonzero retry and no timeout retry | `tests/unit/integrations/test_harness_execution.py` |
| H06 | implemented / verified for mandatory/allowed verifier and execution order | `tests/unit/integrations/test_verification_order.py` |
| H07 | implemented / verified for bounded timeout and no blind retry | `tests/unit/integrations/test_harness_execution.py`, `modules/operations/goal_run.py` |
| H08 | partial | `max_chars` truncation is verified in `tests/unit/integrations/test_harness_execution.py`; full history/memory optimization remains |
| H09 | complete (local scope) | `LocalMemory` save/search/forget, safe context injection, test-split/secret rejection: `tests/unit/integrations/test_local_extended_harness.py:164`, `:181`, `:223` |
| H10 | complete (local scope) | Per-role commands/costs, concurrency, workspace isolation: `tests/unit/integrations/test_local_extended_harness.py:242` |
| H11 | complete (local scope) | Parallel/DAG/event-driven steps with dependency/input flow and event order; invalid graph rejected: `tests/unit/integrations/test_local_extended_harness.py:286`, `:320`, `:373` |
| H12 | partial | Local workspace profile is verified; Docker/Firecracker/gVisor/VM/GPU profiles remain blocked |
| H13 | partial / verified for allowed_paths diff enforcement | `tests/unit/integrations/test_harness_execution.py`; automatic correction/revert policy remains partial |
| H14 | complete (local scope) | Fixed-version skill trigger/false-trigger records; nested command allowlist: `tests/unit/integrations/test_local_extended_harness.py:387`, `:458` |
| H15 | partial / verified for command/output redaction and applied-surface evidence | `integrations/sandboxes/local.py`, `infrastructure/persistence/sqlite_store.py`; full model/tool provenance remains incomplete |
| H16 | partial / verified for command allowlist, workspace isolation and redaction | `integrations/sandboxes/local.py`, `tests/unit/integrations/test_harness_capability_boundaries.py`; external guardrails remain deferred |

Note for H02/H03/H09/H10/H11/H14: "complete (local scope)" is verified by the local subprocess executor `LocalHarnessExecutor` (`src/optimizer_platform/integrations/sandboxes/local_harness.py:37`; bootstrap wiring `src/optimizer_platform/bootstrap/runtime.py:217`). Re-run 2026-12-27 (exit 0): `tests/unit/integrations/test_local_extended_harness.py` 11 passed; `tests/unit/integrations/test_local_extended_harness_review.py` 24 passed (13 test functions, parametrized). The base `LocalSandboxRunner` alone still rejects these surfaces: `tests/unit/integrations/test_harness_capability_boundaries.py` 8 passed (same re-run). Docker/GPU and other live profiles remain NOT_RUN.

## A01–A15

| ID | Status | Evidence |
|----|--------|----------|
| A01 | implemented / verified | Capability rejection before startup/billing: `tests/integration/test_port_orchestration.py`, runtime config validation |
| A02 | implemented / verified | Unknown cost cannot promote: `tests/integration/test_port_orchestration.py`, `tests/integration/test_executable_recovery.py` |
| A03 | implemented / verified | Zero/N/A/unknown cost and config round-trip: `tests/integration/test_contract_roundtrip.py` |
| A04 | implemented / verified | Candidate and adapter export/import hash tests: `tests/unit/modules/test_config_export.py`, `tests/unit/integrations/test_optuna_adapter.py`, `tests/unit/integrations/test_cli_optimizer_adapter.py:110` (export roundtrip) |
| A05 | implemented / verified | Malformed JSON and nonzero CLI upstream: `tests/unit/integrations/test_cli_optimizer_adapter.py:60` (malformed), `:72`/`:99` (nonzero exit); timeout not retried: `:84` |
| A06 | implemented / verified | Timeout is not retried and uncertain execution is held: `tests/unit/integrations/test_openai_compatible.py`, `tests/integration/test_executable_recovery.py` |
| A07 | partial | Crash recovery is verified at settlement and several legacy boundaries; a complete per-boundary fault-injection matrix remains. `tests/integration/test_executable_recovery.py`, `tests/integration/test_start_failure_recovery.py` |
| A08 | implemented / verified | Trusted baseline and tamper tests: `tests/unit/modules/test_trusted_evaluation_boundaries.py` |
| A09 | implemented / verified | Final composed hash and re-evaluation: `tests/integration/test_composition_and_cas.py`, `tests/unit/modules/test_composed_optimizer.py` |
| A10 | implemented / verified | Telemetry failure does not block promotion: `tests/integration/test_port_orchestration.py::test_telemetry_failure_does_not_block_promotion` |
| A11 | implemented / verified | Concurrent reservation and promotion tests in the existing budget/registry suites |
| A12 | implemented / verified | Hidden/test-split context rejection: `tests/unit/modules/test_evaluation_execution_optimization.py`, Optuna and CLI protected-context tests |
| A13 | implemented / verified for local diff scope | `tests/unit/integrations/test_harness_execution.py` |
| A14 | partial | Owned model-server process lifecycle is verified; new sandbox cancellation coverage remains. `tests/integration/test_local_model_server.py`, `tests/unit/integrations/test_service_watchdog.py` |
| A15 | blocked / opt-in live only | No paid live call or model download was made. Optuna mock E2E is not A15 live evidence. |

## OSS I0–I4

| Adapter | I0 | I1 | I2 | I3 | I4 |
|---------|----|----|----|----|----|
| Optuna | verified official contract | verified fake study contract | verified fixed 5.1.0 offline | verified loopback mock smoke; live A15 not run | verified offline mock E2E with promotion/restart/rollback |
| Opik | verified official contract | verified fake client contract | verified fixed 2.5.16 loopback SDK | blocked: live server/credentials | blocked: live evaluation/recovery |
| Strands Evals | official contract reviewed | deferred | deferred | blocked | blocked |
| Harness² | official contract reviewed | deferred | generic CLI boundary only; no adapter-specific I1 | blocked | blocked |
| AutoHarness | official contract reviewed | deferred | generic CLI boundary only; no adapter-specific I1 | blocked | blocked |
| Airbnb AHO | official contract reviewed | deferred | fixed offline benchmark bridge not implemented | blocked | blocked |
| Cisco FAPO | official contract reviewed | deferred | fixed offline chain contract not implemented | blocked | blocked |
| Agent Lightning | official contract reviewed | deferred | fixed offline training contract not implemented | blocked | I0 only; live training/GPU/checkpoint evaluation blocked |

The authoritative machine-readable status is `catalog/oss_adapters.yaml`; operator commands are in `docs/integrations/OSS_ADAPTER_STATUS.md`.

## Final verification (2026-12-27)

- System Python full suite: `445 passed + 3 skipped` (448 collected), exit 0 — re-run 2026-12-27 at fact-check HEAD `6a75561`: `PYTHONPATH=src python3 -m pytest tests -q` (log: `/mnt/e/huggingface/tmp/opencode/fc-pytest-system.log`; summary: `docs/integrations/REMAINING_STATUS.md` 「検証結果」節). Optional Optuna/Opik environment full suite: `448 passed`, exit 0 — same re-run: `PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pytest tests -o addopts='' -q` (log: `/mnt/e/huggingface/tmp/opencode/fc-pytest-venv.log`). Historical (at `7c16a99`): `270 passed, 3 skipped` (system) and `273 passed` (venv).
- `compileall`, fake-demo, executable Optuna/loopback example, and Git diff checks passed (exit 0; same 2026-12-27 fact-check re-run).
- Documentation checks: `python3 scripts/check_docs.py` (procedure: `docs/implementation/VALIDATION.md` 「文書検査」 section) — re-run 2026-12-27, exit 0: `links: 39 checked / 0 missing` (all tracked `.md` files; links inside code spans/fences are excluded), `yaml: 5/5 parsed`. Historical (procedure undocumented at the time): `35 checked / 0 missing`, YAML parsing `4 files`.
- Targeted re-run 2026-12-27 for the H02/H03/H09/H10/H11/H14 and A04/A05 evidence above (exit 0): `tests/unit/integrations/test_local_extended_harness.py` 11 passed, `test_local_extended_harness_review.py` 24 passed, `test_harness_capability_boundaries.py` 8 passed, `test_cli_optimizer_adapter.py` 6 passed — 49 passed total.
- Executable example evidence: `first_exit=0`, `restart_exit=0`, `rollback_exit=0`, `mock_model_calls=4`.
- Commit status: `docs/implementation/FULL_COMPLETION_ROADMAP.md` is tracked (committed at `1f865a3`; the earlier "untracked" statement is stale). At Task 15 (2026-12-28, branch `docs/full-completion`, base `2293e1a`) the working tree carries only this task's ledger/matrix updates, committed by Task 15. Historical: an earlier requested local commit was denied by shell permission (`permission.rejected`); this branch has not been pushed or merged remotely. Live A15 and the remaining live/deferred items (external API, Docker/GPU/VM profiles, OSS I3/I4) remain NOT_RUN/unverified.
