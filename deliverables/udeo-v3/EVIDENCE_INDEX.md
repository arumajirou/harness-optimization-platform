# UDEO v3.0 Evidence Index

| 証跡 | 内容 | 状態 |
|---|---|---|
| /home/az/hop-audit/performance/udeo-v2-20270102/campaign_raw.txt | 13条件ベンチ生ログ（ARM\|run\|summary\|WALL 行） | 進行中→完了後確定 |
| /home/az/hop-audit/performance/udeo-v2-20270102/serial_run*.log 等 | 条件別生ログ 8件以上 | 生成済み |
| /home/az/hop-audit/performance/udeo-v2-20270102/handoff/HANDOFF_EVIDENCE.json | v2 完了検証（PID同一性+腕別最終行+sha256）と v3 引き継ぎ記録 | **V2_VERIFIED 達成**（初回 REFUSED→coverage修復→成功） |
| var/udeo-v3/kpi.json | 自動化KPI（launches/cache_hits/wait/exec/wall、累積） | campaign 実行後 |
| var/udeo-v3/collect_*.txt / campaign_summary_sample.txt | §3 件数整合（collected 1608 vs 1605+5）調整データ | B03 後 |
| var/udeo-v3/task_results.jsonl | runner 構造化結果（Task 単位） | campaign 実行後 |
| var/udeo-v3/evidence/<key>/ | task 別 stdout/stderr/result.json | campaign 実行後 |
| deliverables/udeo-v3/TEST_PERFORMANCE_MATRIX.csv | parse_v2_campaign.py 出力 | B03 後 |
| v1 証跡（udeo-20270102/） | summary 行欠落 → EVIDENCE_INTEGRITY_GAP | 参考のみ |

整合性規則: 証跡欠落・summary 行なしの結果は VERIFIED にしない（runner verify モードが機械的に強制）。