# ADR-RH-005: 監査イベントは構造化JSONL＋SHA256 provenance sidecar、秘密情報は残さない

日付: 2026-12-31 / 状態: 承認

## 決定

- ランタイム監査イベント（lifecycle 遷移、lease 取得/失効、health 判定、再起動、拒否）は追記型 JSONL（`var/logs/runtime-audit.jsonl`）に統一する。イベント形式は既存 watchdog `_event` の field スタイルを拡張。
- model/adapter には SHA256 を registry に記録し、lifecycle 操作の前提として検証する（不一致は拒否）。成果物には provenance sidecar（SHA と検証コマンド）を添える。
- redaction 境界は既存 telemetry 方針（Opik sink の redaction）を踏襲し、環境変数パスワード等の秘密情報をイベント・証跡・設定に保存しない。

## 理由

- 仕様 §4 の「persistent structured audit logs」「SHA256 provenance」と、リポジトリの秘密情報規則（AGENTS.md / RUNBOOK）を両立させるため。
- 単一形式に統一すると evidence collector と rollback 手順の記述が簡潔になる。

## 帰結

- 監査ログの書込み失敗は lifecycle 操作を fail-closed にしないが、supervisor status で未書込み数を報告する。
- PR#56（LoRA台帳 draft）は参照候補として扱い、台帳の所有権は本 registry に一本化する（マージ順序は承認時に再判断）。

## 追記（2026-12-31、J-04 明示ポリシー）

- 調査結論（judge REPORT J-04）: 認可経路は auditor を参照しないため、監査書込失敗は unauthorized lifecycle operation を可能にしない。一方「証拠欠如の黙認」はポリシー違反となり得る。
- 明示ポリシー: (1) 制御フローは fail-open のまま（認可独立）。(2) 重要 lifecycle kind（stop/switch/recover/RecoveryBlocked/ModelStart・StopRequested/`*_denied`）の書込失敗は bounded escalation（`gaps_snapshot()`、maxlen=128 + total）として記録し、CLI lifecycle 出力と `runtime audit` コマンドで必ず表面化。(3) `critical_gaps_total > 0` は RUNBOOK §9 の監視・エスカレーション要件の対象。実装: `runtime_audit.py`（CRITICAL_LIFECYCLE_KINDS、AuditJournal/RuntimeAuditor gaps）、`interfaces/cli/main.py`（_lifecycle_payload）、テスト: tests/unit/modules/test_audit_critical_policy.py、tests/e2e/test_audit_gap_escalation_cli.py。
