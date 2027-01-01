# DECISION_REGISTER (UTEP v1.0)

Status index of ADRs and spec-level decisions (ADR_POLICY.md). Superseded entries are kept, never deleted.

| ID | Title | Status | Date | Affected |
|---|---|---|---|---|
| UTEP-ADR-01 | Enforcement via single execution entrypoint + hooks, not prompts | accepted (spec) | 2027-01-01 | UTEP-R-AG-01/02 |
| UTEP-ADR-02 | SQLite + append-only file evidence; no new DB server | accepted (spec) | 2027-01-01 | DATA_MODEL |
| UTEP-ADR-03 | Compression never removes exit/error semantics | accepted (spec) | 2027-01-01 | UTEP-R-OP-03 |
| UTEP-ADR-04 | Spec work in isolated worktree; canonical dirty checkout untouched | accepted (execution) | 2027-01-01 | process |
| UTEP-ADR-05 | OpenCode integration unverified pending binary + official mechanism research | accepted (spec) | 2027-01-01 | UTEP-R-AG-01, RISK-01 |
| UTEP-ADR-06 | Mutation testing deferred (NOT_RUN, labeled), revisit Phase 13 | accepted (spec) | 2027-01-01 | TDD_GUIDELINES |
| UTEP-ADR-07 | No new Python dependencies added in documentation mission | accepted (execution) | 2027-01-01 | process |
| UTEP-ADR-08 | v1.1 audit lands as additive revision on the same branch (audit/ + validator v1.1 + negative tests); no duplicate Issues/PRs, prior commit preserved | accepted (execution) | 2027-01-01 | audit/, validation/ |
| UTEP-ADR-09 | DAG-scheduler/execution-engine/cache/threat specs bind to existing origin/main implementations (modules/pipeline, modules/reasoning, modules/model_gateway) instead of greenfield redesign | accepted (spec) | 2027-01-01 | HEAD_RECONCILIATION, EXECUTION_ENGINE, DAG_SCHEDULER, CACHE |
| UTEP-ADR-10 | No truly independent reviewer available → INDEPENDENT_REVIEW_NOT_PERFORMED; adversarial self-review recorded, overall classification capped at PARTIALLY_VERIFIED | accepted (process) | 2027-01-01 | audit/JUDGE_REPORT |

## Open questions (recorded, non-blocking)

| Q | Question | Minimum validation | Related |
|---|---|---|---|
| OQ-01 | Which official hook mechanism do Hermes/Codex expose for pre/post command policy? | official docs review in Phase 5 | RISK-02 |
| OQ-02 | Is opencode installable/approved in this environment? | operator approval + binary presence check | RISK-01 |
| OQ-03 | Do RTK/TRS adapters preserve stderr digests by default? | negative-control benchmark (Phase 7) | OP-03 |
| OQ-04 | Should spec base be rebased onto remote branch tip? Measured 2027-01-01: origin/main is 41 commits ahead of f01b4f4 (earlier "43" was stale — corrected). | acceptance-time decision | RISK-08 |