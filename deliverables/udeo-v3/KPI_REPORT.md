# UDEO v3.1 KPI Report（campaign 完了後に実測値で確定）

## 進捗（固定分母 14 Task: B01–B14）
- 完了: _/14（var/udeo-v3/task_results.jsonl + report モードから機械生成）
- BLOCKED（承認外・環境制約）: uv cache prune（ロック保持・強制解除禁止）, SBOM/syft（未導入）, 独立Judge（外部提供なし → 全体 VERIFIED 禁止）, LLM遅延計測（GPU 承認外）

## 自動引き継ぎ（§1）
- v2 campaign（PID 1476849, start field 12337957）完了検知 → 証跡検証（CAMPAIGN_DONE + WALL 35行 + 全 EXIT=0 + shell_rc=0 + sha256）→ HANDOFF_EVIDENCE.json → v3 preflight → v3 Runner 単一起動
- LLM 完了通知を起動条件に不使用（handoff_v2_to_v3.sh が直接 exec）
- 自動引き継ぎ成功率: _%（HANDOFF_EVIDENCE.json status）

## テスト性能（§2: v2 実測を再利用、再実行なし）
- 出典: v2 campaign_raw.txt（SHA 2d68dde 基準、13条件×反復）→ B03 parse → TEST_PERFORMANCE_MATRIX.csv（腕別 median/min/max + serial 比 %）
- 43.73s 等は単一測定値；採用値は median と明記区別

## 証跡件数整合（§3）
- 問題: collected 1608 vs passed 1605 + skipped 5 = 1610
- 調整データ: B03 が collect（addopts あり/なし）と campaign summary を var/udeo-v3/*.txt に保存
- 原因確定まで件数一致を VERIFIED としない（規則を runner verify に実装済み）

## 自動化 KPI（§9、var/udeo-v3/kpi.json から実測）
- subprocess起動回数 / cacheヒット率 / wait/exec 合計 / campaign wall: _
- ユーザー継続指示回数（正常系）: 0（v2→v3 は自動）

## 統合済み改善
- Makefile: PYTHONPATH 絶対化（F4 subprocess 欠陥修復）+ test-parallel（-n 8 --dist loadscope）
- scripts/udeo_campaign.py: スレッド DAG スケジューラ（CPU≤8 slots、GPU/writer/bench 排他、依存カスケード、bounded retry、timeout=プロセスグループ kill、flock 重複拒否、checkpoint/resume、キー変更時キャッシュ無効化、KPI 累積計測）+ tests 20件 green（3回連続）