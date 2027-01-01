# Runtime Integration Matrix — PR #69 (2027-01-01)

Classification distinguishes tested domain code from production call paths. No production configuration was modified and no service was started/restarted.

| Component | Implementation evidence | Production call path | Classification |
|---|---|---|---|
| OpenCode | Existing client/plugin code; new RequestControl pure logic has tests | No verified import/call to runtime reliability or production authenticator | Implemented domain logic; not connected |
| Hermes | Existing agent/tool code; switch policy logic tested | No verified request-control/auth adapter call path | Proposed/unconnected |
| llama-swap | Upstream [PR #949](https://github.com/mostlygeek/llama-swap/pull/949) merged fix for concurrent stop/start process race | No local integration established; unrelated to lease/model identity/readiness | Upstream fix only |
| Basalt | Health/readiness identifiers appear in policy/domain code | No safe live adapter or load-completed callback verified | Proposed |
| Readiness | Identity and endpoint reconciliation functions tested | No production router/Basalt readiness caller found | Implemented and tested; not connected |
| GPU Lease | GPULeaseAuthority/Manager with flock, holder identity, no-follow handling and thread serialization tested | Existing CLI uses operations RuntimeSupervisor plus SqliteLeaseStore path, not this authority | Implemented and tested; not production-integrated |
| Thinking Client | RequestControl replay/expiry logic tested | No production OpenCode/Hermes request path or authenticator adapter | Implemented domain logic; not connected |
| Session switching | Session policy exists in remediation_design; RequestControl requires validated one-use approval | Policy persistence and production authorization adapter not verified | Proposed / unconnected |
| Recovery | State machine, persistence, bounded retry coordinator tested | Existing RuntimeSupervisor CLI is separate; PR69 recovery coordinator has no production caller | Implemented and tested; not connected |

No component in this matrix is classified “production-integrated and verified.” GPU execution status: NOT_RUN.

## Reassessment — 2027-01-02

No new production caller, credentials, service access, or runtime adapter was established. The boot-order change only hardens the library coordinator contract. OpenCode, Hermes Desktop, Basalt, llama-swap, RequestControl, Thinking Client, GPU Lease, and recovery state-machine production paths retain the classifications above. Real integrations remain BLOCKED/NOT_RUN where access or approval is required.

## F18/F23 implementation reassessment — 2027-01-02

The evidence module now provides a canonical Ed25519 detached-signature API.
The boot coordinator now supervises checks in spawned worker processes with
timeouts, cancellation, crash detection and cleanup. Both remain library-only:
no external signing service/trust-store provider or production boot caller is
wired. The worker design also requires pickleable callbacks and cannot prove
interruption of an uninterruptible kernel task or a callback that escapes the
worker process group. These limits are reflected in the finding statuses.
