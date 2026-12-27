# fake MVP の検証と再現手順

この資料は fake backend に加え、allowlisted local execution、独立 verifier、loopback model backend、Optuna/Opikのfixed-version offline adapterの検証手順です。実行結果と終了コードは `var/runs/unified-platform-20261227/RUN_LOG.md` に記録します。R/H/A/OSSの完整な状態は [COMPLETION_MATRIX.md](COMPLETION_MATRIX.md) を参照してください。

## 全テスト

```bash
PYTHONPATH=src python3 -m pytest tests -o addopts='' -q
```

対象は、契約・単体・SQLite 統合・fake E2E・CLI・example の実行です。`experiment run` は PASS 以外（FAIL/INCONCLUSIVE）を終了コード 1 で返すため、期待される拒否シナリオと実行エラーを区別して確認します。

## 文書検査

文書間の相対リンクと YAML の解析可否を、追跡ファイル（`git ls-files` で列挙）を対象とする再実行可能スクリプトで検査する。コードスパンとコードフェンス内のリンクは例示用テキストのため対象外。

```bash
python3 scripts/check_docs.py
```

2026-12-27 実測（終了コード 0）:

```text
links: 39 checked / 0 missing
yaml: 5/5 parsed
```

missing のリンクまたは YAML 解析失敗がある場合は該当行を1行ずつ出力し、終了コード 1 で失敗する。文書修正時のリンク切れ・YAML 破損の検証手段として使用する。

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

## ローカルLLMサーバーの起動失敗からの復旧

`examples/local_model_server/flaky_server.py` はモデルを読み込まない代役で、指定回数だけ起動に失敗します。次の例は、起動失敗、未実行のままの保留、再実行による復旧を再現します。

```bash
export PYTHONPATH=src
WORK="$(mktemp -d)"
cat > "$WORK/server.json" <<JSON
{"command": ["python3", "examples/local_model_server/flaky_server.py", "--port", "18999",
             "--state", "$WORK/launches", "--fail-times", "3"],
 "health_url": "http://127.0.0.1:18999/health", "log_path": "$WORK/server.log",
 "startup_timeout": 10, "max_start_attempts": 2, "backoff_seconds": 0.1}
JSON
CLI="python3 -m optimizer_platform.interfaces.cli.main --db $WORK/demo.sqlite"
$CLI experiment create --id e1
$CLI experiment run --id e1 --model-server "$WORK/server.json"  # 2回失敗: execution_not_started、終了コード 1
$CLI experiment run --id e1 --model-server "$WORK/server.json"  # 4回目の起動で復旧: PASS、終了コード 0
$CLI model-server ensure --config "$WORK/server.json"           # already_running
kill "$(cat "$WORK/server.log.pid")"                            # この例で起動した代役だけを停止
```

実サーバーでは `configs/profiles/local_model_server.example.json` を複製し、起動コマンドと health URL を設定します。

- 接続拒否のときだけ起動します。応答はあるが未準備のサーバーは待つだけで、二重起動しません。
- 起動回数は `max_start_attempts` で制限します。停止するのは、自分が起動して準備完了にならなかったプロセスだけです。
- 起動したサーバーは CLI 終了後も動き続けます。PID は `<log_path>.pid`、出力は `log_path` に残ります。
- 起動コマンドは呼び出し元の環境変数を引き継ぎます。設定ファイルに秘密情報を書かないでください。
- adapter は、要求が受理も課金もされていないと保証できる場合だけ `ExecutionNotStarted` を送出します。この場合は予約を解放し、試行を `START_FAILED` として同じ冪等キーで再実行できます。送信後の切断や timeout は従来どおり `EXECUTION_UNCERTAIN` で保留します。

## 検証済みの安全境界

- candidate は完全構成の canonical SHA-256 で識別し、nested config を不変に保つ。
- aggregate quality だけでは PASS にならない。paired differences の片側 Student-t 信頼下限を使用する。
- unknown cost を zero cost にせず、quality と設定済み cost improvement の両方を昇格条件にする。
- failed/uncertain の実行を PASS に換算しない。
- SQLite の予約・settlement・試行終端・deployment CAS を永続化し、保存済み execution から再開する。
- rollback 後の既存 PASS 報告だけで候補を再昇格しない。

## 残存制限

- allowlisted local sandbox、独立 verifier、loopback OpenAI-compatible model backend、Optuna/Opikのoffline adapterは実装・検証済みです。Docker/VM/GPU sandbox、Harness²、Strands Evals、AutoHarness、Airbnb AHO、Cisco FAPO、Agent Lightning、paid live API、live trainingは未実装・未検証です。
- Student-t は paired task differences の独立性を仮定します。多重比較補正と最終 test split の自動的な独立再確認は未実装です。
- 連続スコアを許可する fake 契約では、per-successful-task cost の成功判定が score `>= 0.5` です。実運用では binary task outcomes を必須にする必要があります。
- `model-server ensure` は常駐監視ではなく、呼び出した時点で復旧します。起動待ちの CLI 自体が強制終了された場合、起動途中のサーバーは残ることがあります。
- external billing の照合 API、詳細な model/tool 呼出し provenance、artifact store は未実装です。reservation と trial の間でクラッシュした場合は open reservation の手動照合が必要なことがあります。

## 実行可能なlocal/mock E2E（2026-12-27）

```bash
# optional fixed-version environment
python3 -m venv /mnt/e/huggingface/tmp/opencode/optuna-venv
/mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pip install 'optuna==5.1.0' 'opik==2.5.16'

# full suite with optional offline contracts
PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pytest tests -o addopts='' -q

# reproducible real adapter path: proposal -> mock HTTP -> independent gate -> promote -> restart -> rollback
PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python examples/executable_experiment/run.py

# adapter status
PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main integrations status
```

期待結果は全テスト合格、exampleの `first_exit` / `restart_exit` / `rollback_exit` が0、mock model callsが4です。これらはlive upstreamやA15の実接続証明ではありません。
