# UDEO v3.1 KPI Report（実測確定版）

## 進捗（固定分母 14 Task: B01–B14）
- 完了: **14/14 VERIFIED**（REUSED 8 + 新規実行 6；rc=0；report: statuses VERIFIED=14）
- BLOCKED（承認外・環境制約）: uv cache prune（ロック保持・強制解除禁止）, SBOM/syft（未導入）, 独立Judge（外部提供なし → 全体 VERIFIED 禁止）, LLM遅延計測（GPU 承認外）

## 自動引き継ぎ（§1）
- v2 campaign（PID 1476849, start field 12337957）完了検知 → 証跡検証 → **HANDOFF_EVIDENCE.json status=V2_VERIFIED**（wall_lines=36, sha_raw=6f2f3150…, sha_stdout=f96e13a1…）→ v3 preflight（14 tasks）→ v3 Runner 単一起動
- 初回 handoff は coverage run1 失敗（EXIT=1）で **HANDOFF_REFUSED**（設計どおり引き継ぎ拒否）→ 原因修復（.gitignore へ .coverage* 追加）→ coverage 腕のみ再測（run2 EXIT=0, 160.84s）→ 腕別最終行規則で再検証 → 引継ぎ成功
- LLM 完了通知を起動条件に不使用（handoff_v2_to_v3.sh が直接 exec）；自動引き継ぎ成功率: 1/1（拒否→修復→成功を含む）

## テスト性能（§2: v2 実測を再利用、再実行なし）
- 出典: v2 campaign_raw.txt（SHA 2d68dde 基準）→ B03 parse → TEST_PERFORMANCE_MATRIX.csv（13腕、採用値=EXIT0 腕の median）
- serial 127.50s 基準: xdist n2 63.84(-49.9%) / n4 43.53(-65.9%) / n6 25.11(-80.3%) / **n8 24.29(-80.9%)**
- 分配: load 44.06(-65.4%) / loadscope 34.61(-72.9%) / loadfile 58.42(-54.2%) / worksteal 32.87(-74.2%)
- testmon: cold 123.60(-3.1%) / warm 131.03(+2.8%) / changed 125.58(-1.5%) → 中立（採用見送り、v1 claimed の -68% は未再現）
- coverage 160.84(+26.1%) all_exit0=False（run1 失敗は raw に記録、run2 採用）
- B08 ruff: WALL=0.87s RSS=63.8MB（bench 実測）

## 証跡件数整合（§3）
- v2 時点: collected 1608 vs 1605 passed + 5 skipped = 1610
- 現測（v3 worktree, addopts なし）: **1628 collected**（新規テスト 20件追加分を含む）; campaign summary 1605+5=1610（v2 baseline 基準）
- 件数差異の原因候補: collect 条件（addopts 有無・worktree のテスト追加）の不一致。node-ID レベル照合未実施のため **件数一致は VERIFIED 相当にしない**（残課題）
- 証跡瑕疵（記録）: collect_default.txt は tail  grabs が docs 行を取得（noaddopts 版は有効）

## 自動化 KPI（§9、var/udeo-v3/kpi.json 実測）
- subprocess 起動: 6（resume 後セグメント）/ cache ヒット: 8 / llm_calls: 0 / wall: 157.09s / exec 合計: 157.09s
- ユーザー継続指示回数（正常系）: 0（v2→v3 は自動; 中断後の resume も runner 自動）
- disk: / 97% / /mnt/e 96% / uv cache 12.83GB（B09）
- audit: HEAD 2d68dde / 変更 7 / open issues 10（B01）

## 統合済み改善
- Makefile: PYTHONPATH 絶対化（F4 subprocess 欠陥修復）+ test-parallel（-n 8 --dist loadscope）
- scripts/udeo_campaign.py: スレッド DAG スケジューラ + handoff + parser 修正 + tests 20件 green
- push/readback: origin/chore/udeo-v3-20270102 = 5b966fc（B11/B14 証跡、git ls-remote 一致）