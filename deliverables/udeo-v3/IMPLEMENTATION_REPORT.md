# UDEO v3.1 実装レポート

## 変更一覧（branch chore/udeo-v3-20270102、起点 origin/main 2d68dde）
1. `Makefile` — PYTHONPATH=$(CURDIR)/src 絶対化 + test-parallel（-n 8 --dist loadscope、CPU≤8）
2. `scripts/udeo_campaign.py` — 永続バッチ Campaign Runner（stdlib のみ、新規フレームワークなし）
   - 7モード: preflight / dry-run / run / resume / status / verify / report
   - **スレッド DAG スケジューラ（v3.1）**: 独立Task並行実行、CPU slots≤8、writer/GPU/bench 排他セマフォ（固定取得順=デッドロック回避）、依存失敗→カスケード BLOCKED＋独立Task継続、bounded retry（transient のみ≤3）、timeout は start_new_session+killpg でプロセスグループ回収、flock 重複起動拒否、checkpoint/resume、evidence key（task+cmd+acceptance+tree+dep/tool hash）一致でキャッシュ再利用・入力変更で自動無効化、KPI（launches/cache_hits/wait/exec/wall）累積計測
   - 証跡整合: VERIFIED 記録は stdout に acceptance パターン存在を必須（v1 欠陥の回帰防止）；report は task 別最終状態
3. `scripts/udeo/handoff_v2_to_v3.sh` — §1 自動引き継ぎ: PID+start field 同一性 → 証跡検証（CAMPAIGN_DONE/WALL35/EXIT0/sha256）→ HANDOFF_EVIDENCE.json → preflight → Runner exec（LLM 非介在）
4. `scripts/udeo/` — run_campaign.sh / run_command_campaign.sh / cache_bench.py / parse_v2_campaign.py（v2 資産の GitHub 保存）
5. `tests/unit/scripts/test_udeo_campaign.py` — 12件: manifest検証/key安定/結果記録/retry分類/defect/dry-run/verify整合/resume/並行+CPU上限/依存順序+bench分離/writer+GPU排他/循環拒否/カスケード+独立継続/timeout回収/重複拒否/スレッドenv上限/キャッシュ無効化
6. `tests/integration/scripts/test_runner_synthetic_e2e.py` — §7 合成Campaign E2E: 正常→一時障害(retry復旧)→恒久障害(カスケード)→独立継続→resume(キャッシュ再利用)→入力変更無効化→verify→report
7. `tests/unit/scripts/test_makefile_conventions.py` — Makefile 規約ガード 2件
8. `deliverables/udeo-v3/` — CAMPAIGN_MANIFEST.json（resource_class 付き14 Task）, RESOURCE_POLICY.json, ACCEPTANCE_MATRIX.json, CONTEXT_BENCHMARK.json（バイト削減として明記、トークン削減率は未測因此不 claim）, OSS/REJECTION CSV, BASELINE/TASK_DAG（v2 から）, KPI/EVIDENCE/実装/独立Judge 報告書

## 検証エビデンス
- 対象テスト 20件 green ×3回連続（4.4-4.6s、exit 0、summary 行保存）
- preflight: 14 tasks、トポロジカル順 B01→B02→B03→B05→B06→B07→B08→B09→B04→B10→B12→B13→B11→B14
- 合成E2E: phase1 rc=1（C FAILED/E BLOCKED/D 継続）、phase2 rc=0（cache_hits≥3、launches 累積≥5）

## BLOCKED（承認外）
- uv cache prune（EXIT=124 ロック保持）、SBOM（syft 未導入）、独立Judge（外部なし）、LLM遅延（GPU 承認外）