# Requirement-to-evidence matrix

Verified through 2026-12-27. `implemented` means code exists; `verified` means the cited test or execution passed. `blocked` and `deferred` items are not completed. Fake/mock evidence is distinguished from live upstream validation.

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
| H02 | blocked / deferred | Enabled Supervisor/Worker is rejected before execution; no verified role-delegation executor. `tests/unit/integrations/test_harness_capability_boundaries.py` |
| H03 | blocked / deferred | Enabled planning is rejected before execution; no verified planner executor. Same boundary test |
| H04 | partial / verified for allowlist and allowed_tools enforcement | `tests/unit/integrations/test_harness_capability_boundaries.py`, `tests/unit/integrations/test_harness_execution.py`; priority-based tool selection remains partial |
| H05 | implemented / verified for known nonzero retry and no timeout retry | `tests/unit/integrations/test_harness_execution.py` |
| H06 | implemented / verified for mandatory/allowed verifier and execution order | `tests/unit/integrations/test_verification_order.py` |
| H07 | implemented / verified for bounded timeout and no blind retry | `tests/unit/integrations/test_harness_execution.py`, `modules/operations/goal_run.py` |
| H08 | partial | `max_chars` truncation is verified in `tests/unit/integrations/test_harness_execution.py`; full history/memory optimization remains |
| H09 | blocked / deferred | Memory-enabled execution is rejected; test-split and secret-protection validation exists. Same boundary test |
| H10 | blocked / deferred | Only single-agent execution is verified; multi-agent counts are rejected. Same boundary test |
| H11 | blocked / deferred | Parallel, DAG and event-driven execution are rejected; sequential execution is verified. Same boundary test |
| H12 | partial | Local workspace profile is verified; Docker/Firecracker/gVisor/VM/GPU profiles remain blocked |
| H13 | partial / verified for allowed_paths diff enforcement | `tests/unit/integrations/test_harness_execution.py`; automatic correction/revert policy remains partial |
| H14 | blocked / deferred | Enabled skills are rejected before execution; no verified skill executor. Same boundary test |
| H15 | partial / verified for command/output redaction and applied-surface evidence | `integrations/sandboxes/local.py`, `infrastructure/persistence/sqlite_store.py`; full model/tool provenance remains incomplete |
| H16 | partial / verified for command allowlist, workspace isolation and redaction | `integrations/sandboxes/local.py`, `tests/unit/integrations/test_harness_capability_boundaries.py`; external guardrails remain deferred |

## A01–A15

| ID | Status | Evidence |
|----|--------|----------|
| A01 | implemented / verified | Capability rejection before startup/billing: `tests/integration/test_port_orchestration.py`, runtime config validation |
| A02 | implemented / verified | Unknown cost cannot promote: `tests/integration/test_port_orchestration.py`, `tests/integration/test_executable_recovery.py` |
| A03 | implemented / verified | Zero/N/A/unknown cost and config round-trip: `tests/integration/test_contract_roundtrip.py` |
| A04 | implemented / verified | Candidate and adapter export/import hash tests: `tests/unit/modules/test_config_export.py`, `tests/unit/integrations/test_optuna_adapter.py`, `tests/unit/integrations/test_cli_adapter.py` |
| A05 | implemented / verified | Malformed JSON and nonzero CLI upstream: `tests/unit/integrations/test_cli_adapter.py` |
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

- System Python full suite: `270 passed, 3 skipped`; optional Optuna/Opik environment full suite: `273 passed`.
- `compileall`, fake-demo, executable Optuna/loopback example, relative-link checks (35 checked / 0 missing), YAML parsing (4 files), and Git diff checks passed.
- Executable example evidence: `first_exit=0`, `restart_exit=0`, `rollback_exit=0`, `mock_model_calls=4`.
- The requested local commit was denied by shell permission (`permission.rejected`). No commit, push, or remote merge was completed; the staged implementation remains uncommitted. Live A15 and the blocked/deferred items above remain unverified.
