# AGENT_ENFORCEMENT_V11 — enforcement architecture + per-agent classification (Phase 5)

Design target (mission §7): `Agent → Tool Execution Gateway → Policy Enforcement → Command Router → Tool Registry → Execution Supervisor → Evidence Store → Independent Verifier`.

Rule: a prompt instruction is never enforcement. Enforcement = a mechanism that blocks or records bypass with observable evidence. Existing repo mechanism `BoundedExecution` (modules/pipeline/execution.py: allowlist refusal, no host downgrade, killpg+reap) is the binding anchor for UATEP EXECUTION_ENGINE/HOOKS specs (HEAD_RECONCILIATION §superseding).

## Per-agent classification

| Agent | Mechanism observed | Mandatory-tool invocation | Bypass prevention | Classification |
|---|---|---|---|---|
| OpenCode | binary ABSENT on host; `~/.config/opencode/plugins/` + opencode.json exist (plugin mechanism real on configured hosts) | via plugin/pre-tool hook binding to gateway — **not testable here** | plugin allowlist + gateway refusal (design) | **UNVERIFIED** (RISK-01; ADR-05) |
| Hermes | v1.1.2 installed; hooks/plugin config surface exists (`~/.hermes/config.yaml`) | pre-execution hook → gateway; post-execution evidence capture (design) | hook failure → fail-closed policy (design, untested) | **PARTIALLY_ENFORCED** (mechanism exists; enforcement test NOT_RUN) |
| Codex | codex-cli 0.180.0 installed; config/execution controls documented officially | approval gates + command allowlist via official config (design) | sandbox/approval default-deny (design) | **PARTIALLY_ENFORCED** (integration test NOT_RUN) |

## Bypass paths evaluated

Direct shell, subprocess, MCP execution, plugin execution, alternate PATH: all must route through the gateway; any path that cannot be gated is classified UNVERIFIED and listed in RISK_REGISTER (no silent assumption). Fallback behavior when preferred tool unavailable: registry fallback table (TOOL_REGISTRY_SPECIFICATION.md), never correctness-sacrificing substitution.

## Evidence requirements

Every enforcement decision emits an Evidence Record (append-only, hash-chained per DATA_MODEL); Independent Verifier re-checks hashes and exit codes. Verification of these records is currently DESIGN_ONLY — no runtime enforcement claim is made (mission §18: integration ≠ enforcement ≠ verified).