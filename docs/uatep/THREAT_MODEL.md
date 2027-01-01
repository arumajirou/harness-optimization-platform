# THREAT_MODEL (UTEP v1.0)

Anchors: SECURITY_ARCHITECTURE.md. Method: STRIDE-lite per surface; each threat maps to a control + gate + test.

| ID | Surface | Threat (STRIDE) | Control | Gate/Test |
|---|---|---|---|---|
| TM-01 | Router | prompt-injected task_class spoofing a privileged class | task classes typed; privileged classes need approval | approval-gate test |
| TM-02 | Execution | command injection via args | argv-only construction; shell class flagged | negative injection tests |
| TM-03 | Execution | path traversal / symlink escape | resolved-path confinement gate | traversal test |
| TM-04 | Evidence | secret leakage into logs/evidence | env allowlist + secret-pattern redaction before persist | redaction tests + scan |
| TM-05 | Evidence | tampering / replay of old records | hash chain + seq binding; replay re-verified for critical classes | chain-break fault injection |
| TM-06 | Cache | cache poisoning (stale/malicious result served) | key binds tool version hash; critical-class re-verification | poisoning test |
| TM-07 | Registry | tool substitution (PATH shim attack) | absolute-path resolution + version probe + hash stamp | collision/substitution test |
| TM-08 | Supervisor | orphan/zombie processes after timeout | killpg + zero-children verification | stress test (repo pattern) |
| TM-09 | Approval | approval bypass / reuse | single-use artifacts bound to request hash | bypass test |
| TM-10 | Adapter | agent hook spoofing (unknown profile) | agent_profile validation; unknown ⇒ 404 fail-closed | adapter test |
| TM-11 | DoS | resource exhaustion via concurrent governed runs | bounded pools, single-writer, CPU≤8/GPU≤1 | concurrency test |
| TM-12 | Supply chain | malicious dependency added | approval + lockfile + audit scan | process rule (policy test) |

Residual risks: hook mechanisms for Hermes/Codex/OpenCode are unverified (Phase 0/AGENT_INTEGRATION) — tracked UTEP-RISK-03/04; Mermaid rendering unverified — limitation noted.