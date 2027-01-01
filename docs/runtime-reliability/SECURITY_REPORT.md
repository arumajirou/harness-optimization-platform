# SECURITY_REPORT — runtime_reliability (2027-01-01 更新)
- Scanner: gitleaks detect --no-git 対象 = runtime_reliability modules + docs + tests。結果は commit evidence に記録 (v1.0: 0 findings; 更新分も再実行して記録)。
- Path traversal: `propose_fix` は backup_dir が元 config の parent 外への escape を拒否 (test GREEN)。`evidence.verify_manifest` は manifest 内の `..`/絶対パス/symlink 経由の base 逸脱を `escape:` として報告し追跡しない (judge round-1 Minor-6 修復、test GREEN)。他モジュールは caller 提供 path のみ。
- Command injection: 全モジュールは subprocess を起動しない。signals.py はテキスト解析のみ。
- Log injection: DriftFinding.safe_detail() は CR/LF を escape (test GREEN)。SignalRecord は journal 行から構造化値のみ。
- PID reuse: lease は (pid, start_time, boot_id) を同一性トリプルとして扱う。expired + 記録 identity 生存 → PidReusedError fail-closed。**前 boot レコードは boot_id 不一致で回収** (再起動後の stale lease 誤使用を防止)。
- Lock ownership: release は owner+pid 一致時のみ。破損 lock → LeaseCorruptError (fail-closed、黙った acquire 禁止)。recovery state 破損 → RecoveryStateCorruptError (fail-closed)。
- Symlink/privilege: lease/state/manifest は tmp+rename 原子的書込。setuid なし、権限操作なし。
- Secrets: code/tests/lease record に credentials なし。
- Untrusted configuration: reconciliation は検出と提案のみ; 設定変更の適用は明示承認必須 (by design 未実装)。
- Legacy audit integrity: `verify_manifest` / `SHA256SUMS` detect mismatches against their mutable manifest; they are not authenticity controls.
- Authenticated evidence: `verify_authenticated_manifest` verifies canonical Ed25519-signed manifests against caller-supplied external public keys, revocation IDs, high-water sequence, and independent inventory. Private keys are never written; tests use ephemeral keys. See `EVIDENCE_AUTHENTICATION.md`.
- 未実行 (記録): auditd ルール導入 (候補のみ)、実 GPU 競合テスト (承認ゲート)。


## PR #69 security verification — 2027-01-01

Changed source, changed test files, and `docs/runtime-reliability` were scanned with Gitleaks; all three scans exited 0 with no leaks. Earlier whole-tests scan reported three existing synthetic fixture findings; changed test files scan clean. `uv lock --check` exited 0. `pip-audit` is unavailable, so dependency vulnerability audit is not verified.

Confirmed repairs include no-follow lease opens, held-descriptor reads, unique atomic persistence/evidence output, path traversal and symlink rejection for manifest members, full lease holder identity/token checks, serialized same-process authority operations, and admission held closed across guarded unload. No production configuration, service, database, model, or GPU was touched.

Remaining limits: the authenticated verifier is implemented and tested, but production trust-store provisioning, signing service, external inventory, and durable high-water checkpoint are absent. Legacy unsigned verification remains integrity-only by design and must not be used where authentication is required. Spawn-worker timeout/cancellation, crash detection, termination and cleanup are tested for ordinary blocked callbacks; universal hard interruption of uninterruptible kernel tasks or escaped process groups cannot be guaranteed, so F23 remains BLOCKED. Production authentication and runtime integration are absent.

## Reassessment — 2027-01-02

F14's caller-defined boot-order bypass is closed and regression-tested. F18 now has canonical detached Ed25519 signing and verification with explicit external trust, revocation, inventory, and rollback inputs; production trust provisioning remains blocked. F23 now has spawned worker supervision and bounded normal timeout/cancellation tests; universal hard cancellation remains blocked.

### Final Recovery V5 security and evidence checks

- Changed-file Gitleaks: exit 0, 0 findings across 20 files changed from the fixed starting SHA (`--no-git --redact`). Whole-repository scan: exit 1 with 4 findings in unchanged catalog/test-fixture/generated-pyc paths; no changed file was flagged. No secret values were printed.
- `uv lock --check`: exit 0 after adding the Ed25519 dependency. `pip-audit`: unavailable (neither CLI nor Python module installed).
- Changed-scope Ruff and mypy pass. Repository Ruff has 215 findings; repository mypy has 114 errors across 21 files. No changed-scope findings were reported; existing findings were not suppressed or edited.
- SHA256SUMS has 27 unique entries, all verified. It proves integrity only. F18 production trust, signing, external inventory and durable high-water provisioning remain blocked.
- No production private key, GPU, model, service, system configuration or client configuration was accessed or modified.
