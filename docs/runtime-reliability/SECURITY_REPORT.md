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
- Audit tampering: evidence.py の SHA256SUMS manifest で tamper/missing を検証 (テスト新規)。
- 未実行 (記録): auditd ルール導入 (候補のみ)、実 GPU 競合テスト (承認ゲート)。


## PR #69 security verification — 2027-01-01

Changed source, changed test files, and `docs/runtime-reliability` were scanned with Gitleaks; all three scans exited 0 with no leaks. Earlier whole-tests scan reported three existing synthetic fixture findings; changed test files scan clean. `uv lock --check` exited 0. `pip-audit` is unavailable, so dependency vulnerability audit is not verified.

Confirmed repairs include no-follow lease opens, held-descriptor reads, unique atomic persistence/evidence output, path traversal and symlink rejection for manifest members, full lease holder identity/token checks, serialized same-process authority operations, and admission held closed across guarded unload. No production configuration, service, database, model, or GPU was touched.

Remaining limits: manifest integrity is relative to a mutable manifest; independently authenticating joint evidence+manifest alterations or valid partial manifest truncation requires a trusted external inventory/signature. Synchronous callback timeout/cancellation is not implemented because safely terminating arbitrary Python callbacks is not supported. Production authentication and runtime integration are absent.

## Reassessment — 2027-01-02

F14's caller-defined boot-order bypass is closed and regression-tested. Evidence signing/trust-root lifecycle (F18), safely interrupting hung synchronous checks (F23), and production authentication/runtime wiring remain unresolved. Current Gitleaks runs on changed source, changed test, and runtime-reliability docs each exited 0 with no leaks.
