# RECOVERY_STATE_MACHINE (C6) — Recovery Supervisor
実装: `src/optimizer_platform/modules/runtime_reliability/state.py` + `persistence.py`
状態: STARTING READY BUSY DRAINING UNLOADING UNLOADED LOADING VERIFYING RECOVERING FAILED BLOCKED DEGRADED。
許可遷移表は `state.ALLOWED` に集約 (テストで禁止遷移を検出)。BLOCKED からの復帰は operator gate 経由のみ (ALLOWED["BLOCKED"]={"RECOVERING"})。
復旧順序: 検知→snapshot→lease 確認→in-flight 確認→整合確認→分類→安全方法選択→承認ゲート→実行→health→API 推論→identity 一致→evidence→独立レビュー。原因不明なら停止せず BLOCKED。
**永続化 (Phase D Recovery State Persistence)**: `PersistentRecoveryStateMachine` は全遷移後に状態を原子的に保存 (tmp+rename)。クラッシュ後は `load()` で再開; 破損ファイルは RecoveryStateCorruptError (fail-closed、STARTING への黙ったリセット禁止)。未知 state は読み込み拒否。
**Recovery crash/rollback**: 復旧中のクラッシュも状態は保持され、許可路径 (RECOVERING→VERIFYING→READY など) で再開可能。API timeout 時の VERIFYING→FAILED→RECOVERING→VERIFYING→READY 路径を retry budget で制限 (テスト済み)。
テスト: legal path / forbidden transitions / blocked operator gate / persist across crash / corrupt fail-closed / crash resume / timeout path。
