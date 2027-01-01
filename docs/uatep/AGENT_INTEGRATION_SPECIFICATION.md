# AGENT_INTEGRATION_SPECIFICATION (UTEP v1.0)

Requirement anchors: UTEP-R-AG-01/02. Honesty rule: mechanisms not verified against official documentation are marked `unverified` and disabled by default.

## 1. Per-agent integration surface

| Agent | Baseline presence | Integration mechanism (status) |
|---|---|---|
| Hermes | present (`~/.local/bin/hermes`) | plugin/hook mechanism per Hermes docs; UTEP adapter posts pre/post hook payloads to /v1/hooks/hermes/*. **UNVERIFIED** against official docs in this mission — must be confirmed during implementation Phase 5 |
| Codex | present (`~/.local/bin/codex`) | config-level command allowlist + wrapper script enforcement. **UNVERIFIED** — confirm official config surface in Phase 5 |
| OpenCode | **absent from baseline PATH** (Phase 0 evidence) | prerequisite: install/verify binary (needs approval — dependency installs are gated); mechanism research deferred. Tracked as risk UTEP-RISK-03 |
| Compatible future agents | n/a | adapter contract: normalize to CommandRequest; unknown agent_profile ⇒ 404, fail-closed |

## 2. Enforcement points (mandatory vs advisory)

| Control | Class | Mechanism |
|---|---|---|
| Routed execution for governed task classes | mandatory | agent wrapper/alias replacing direct shell for those classes; engine refuses unrouted privileged ops |
| Command allow/denylist | mandatory | policy engine (execution gate) |
| Approval gates for privileged ops | mandatory | approval artifact required; absence ⇒ blocked (exit 3) |
| Timeout/resource budgets | mandatory | supervisor enforcement |
| "Prefer rg over grep" style guidance | advisory | documentation/prompt only; never counted as compliance (UTEP-R-AG-02) |

A prompt alone does not guarantee tool usage; compliance metrics count mandatory controls only, measured from evidence (KPI-01/02).

## 3. Hook payload contract (normalized)

`{agent, hook: pre|post, request_id, task_class, command_hint, cwd, outcome?}` — adapters translate agent-specific fields; no agent vocabulary past the adapter boundary (BOUNDED_CONTEXTS rule 1).

## 4. Failure handling & retries

- Hook delivery failure ⇒ agent-side default-deny for governed classes (fail-closed) + evidence record on UTEP side when reachable.
- Retry control belongs to execution budget (UTEP-R-EX-04), not to hooks.

## 5. Human approval gates

Privileged classes (destructive fs ops, service control, dependency install, GPU) require approval artifact; gate blocks and records; approvals are single-use, bound to request hash.