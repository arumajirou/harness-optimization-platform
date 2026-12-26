# fake MVP の検証と再現手順

この段階は、外部 API・モデル download・GPU・OSS adapter を使わない fake backend の検証です。実行結果と終了コードは `var/runs/unified-refactor-20261226/RUN_LOG.md` に記録します。

## 全テスト

```bash
PYTHONPATH=src python3 -m pytest tests -o addopts='' -q
```

対象は、契約・単体・SQLite 統合・fake E2E・CLI・example の実行です。`experiment run` は PASS 以外（FAIL/INCONCLUSIVE）を終了コード 1 で返すため、期待される拒否シナリオと実行エラーを区別して確認します。

## 再現例

```bash
PYTHONPATH=src python3 examples/fake_experiment/run.py
```

`fake-demo` は、一時 SQLite 上で2つの fake optimizer、合格候補の昇格、再開、品質 regression の拒否、証拠不足の保留、rollback を実行します。unknown cost の保留は次の CLI lifecycle の `--cost-unknown` でも再現できます。

## CLI lifecycle

```bash
export PYTHONPATH=src
DB="$(mktemp /mnt/e/huggingface/tmp/opencode/optimizer-demo.XXXXXX)"
CLI="python3 -m optimizer_platform.interfaces.cli.main"

$CLI --db "$DB" experiment create --id e1 --budget 10000000 \
  --floor 0.8 --baseline-quality 0.9 --candidate-quality 0.92
BASELINE_HASH="$(python3 -c 'from optimizer_platform.contracts.candidate import canonical_hash; print(canonical_hash({"model_ref":"baseline","prompt_ref":"p1"}))')"
CANDIDATE_HASH="$(python3 -c 'from optimizer_platform.contracts.candidate import canonical_hash; print(canonical_hash({"model_ref":"candidate","prompt_ref":"p1"}))')"
$CLI --db "$DB" deployment promote --hash "$BASELINE_HASH" --evaluated "$BASELINE_HASH"
$CLI --db "$DB" experiment run --id e1
$CLI --db "$DB" experiment status --id e1
$CLI --db "$DB" deployment status
$CLI --db "$DB" deployment rollback
$CLI --db "$DB" experiment run --id e1
```

最後の再開は、rollback 済み候補を再昇格せず、試行と課金を重複させないことを確認するコマンドです。unknown cost の例は、新規 experiment を `--cost-unknown` で作成し、`experiment run` が `INCONCLUSIVE`/終了コード 1 になることを確認します。

## 検証済みの安全境界

- candidate は完全構成の canonical SHA-256 で識別し、nested config を不変に保つ。
- aggregate quality だけでは PASS にならない。paired differences の片側 Student-t 信頼下限を使用する。
- unknown cost を zero cost にせず、quality と設定済み cost improvement の両方を昇格条件にする。
- failed/uncertain の実行を PASS に換算しない。
- SQLite の予約・settlement・試行終端・deployment CAS を永続化し、保存済み execution から再開する。
- rollback 後の既存 PASS 報告だけで候補を再昇格しない。

## 残存制限

- fake adapter だけで、隔離 sandbox、real/local/API model、Docker、Harness²、Strands Evals、GEPA などの実接続は未実装です。
- Student-t は paired task differences の独立性を仮定します。多重比較補正と最終 test split の自動的な独立再確認は未実装です。
- 連続スコアを許可する fake 契約では、per-successful-task cost の成功判定が score `>= 0.5` です。実運用では binary task outcomes を必須にする必要があります。
- external billing の照合 API、詳細な model/tool 呼出し provenance、artifact store は未実装です。reservation と trial の間でクラッシュした場合は open reservation の手動照合が必要なことがあります。
