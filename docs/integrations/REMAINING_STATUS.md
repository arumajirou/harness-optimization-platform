# 41項目 実装・検証状況（2026-12-27）

## 結論

- 対象ブランチ: `impl/remaining-20261227`、基準HEAD: `d108c58`。現在の未コミット変更は保持した。
- 対象inventory: `R01–R10`、`H01–H16`、`A01–A15` の41項目。`7c16a99:docs/implementation/COMPLETION_MATRIX.md` はhistorical referenceであり、現行ブランチのcode/testsを優先した。
- 現行のfake/local/loopback contract範囲では、**complete 34件、partial 0件、unstarted/B 7件**。
- 進捗は partial をちょうど `0.5` として計算する: `(34 + 0.5 × 0) / 41 = 82.93%`。
- 旧11件のpartial（R02、R10、H01、H04、H08、H12、H13、H15、H16、A07、A14）は、今回のlocal fake/contract受入範囲で完了と判定した。
- Bは、実エグゼキュータやopt-inのlive capabilityが必要な7項目だけ。fakeの拒否・永続化・mock HTTPを実接続済みとはみなさない。
- Slice 3のevaluator変更は除外した。evaluator、hidden tests、quality floor、operator policyの最適化は行っていない。
- `docs/superpowers/plans/2026-12-27-remaining-implementation.md` の31項目/A11/B20は別のhistorical planであり、この41項目表の集計とは混同しない。

## 判定の定義

- **complete**: 現行codeと、fake/local/loopback contractまたはlocal subprocessの受入テストで確認済み。実API、Docker、GPU、外部モデルダウンロードまで完了した意味ではない。
- **partial**: local fake/contractでさらに実装可能な残作業がある項目（現在0件）。
- **unstarted/B**: 実エグゼキュータ、外部接続、またはopt-inライブ実行の個別承認が必要な項目。今回実装していない。

## 41項目マトリクス

| ID | 判定 | 現行の証拠・範囲 |
|---|---|---|
| R01 | complete | `ModelBackendRunner`とfake/local/loopback contract。実外部APIは`NOT_RUN`。 |
| R02 | complete | Harness candidate/version、editable H surface、保護policy、stable complete-config hash/export。未対応surfaceは明示拒否。 |
| R03 | complete | allowlistされたlocal workspaceでのsubprocess実行。container/VM実行は`NOT_RUN`。 |
| R04 | complete | paired non-inferiority gate、品質下限、cost gateの実行パスとテスト。 |
| R05 | complete | zero/N/A/unknownを含むcost category、mock usage、永続化。live price validationは`NOT_RUN`。 |
| R06 | complete | evaluated hashを使うCAS promotionと競合 rejection。 |
| R07 | complete | rollback、settlement/dispatch/finalize/evaluation/promotionのcrash recovery。 |
| R08 | complete | durable execution intentと再開時の重複dispatch防止。 |
| R09 | complete | atomic reservation、budget snapshot、execution intentのSQLite永続化。 |
| R10 | complete | Evidence/Promotion manifestとmodel/tool hash-only provenance。外部artifact storeはこのlocal contract範囲外。 |
| H01 | complete | `task_decomposition`の`max_subtasks`/`order`をselectorへmappingし、実呼出し順と同一タスク集合のpaired gateを検証。 |
| H02 | **B / unstarted** | Supervisor/Workerの役割委譲executorと委譲費用の実証が必要。 |
| H03 | **B / unstarted** | planner/replan executorと呼出し計上の実証が必要。 |
| H04 | complete | command/tool allowlistとpriorityに基づく許可ツール選択。 |
| H05 | complete | known nonzero retry、timeout時の盲目的再送防止。 |
| H06 | complete | mandatory/allowed verifier、verification order、独立verifier。 |
| H07 | complete | bounded timeout、timeout再送防止、process-group cleanup。 |
| H08 | complete | history/related files、compression、`max_chars` truncationとcontextメタデータ。memoryはH09のB。 |
| H09 | **B / unstarted** | memory executorとtest-split/secret混入防止の実証が必要。 |
| H10 | **B / unstarted** | multi-agent executor、役割別費用、conflict計測の実証が必要。 |
| H11 | **B / unstarted** | parallel/DAG/event-driven executor、依存順と作業領域分離の実証が必要。 |
| H12 | complete | verified `local` profileのみを有効化し、未検証profileはworkspace作成前に拒否。Docker等は`NOT_RUN`。 |
| H13 | complete | `allowed_paths`違反をrejectし、`revert_on_failure`で復旧。未検証の`auto_fix`は拒否。 |
| H14 | **B / unstarted** | fixed-version skill executorと発火/誤発火の成果記録の実証が必要。 |
| H15 | complete | output/config redaction、applied-surface metadata、model/tool hash-only provenance。 |
| H16 | complete | command allowlist、fresh workspace isolation、安全なsecurity control。外部guardrailは`NOT_RUN`。 |
| A01 | complete | capability rejectionをstartup/billing前に実施するruntime/configテスト。 |
| A02 | complete | unknown costをpromotionに使わないことを検証。 |
| A03 | complete | zero/N/A/unknown costとconfig round-tripを検証。 |
| A04 | complete | candidate/adapter export/importとcomplete hashを検証。 |
| A05 | complete | CLI optimizer adapterのmalformed JSON、nonzero upstream、protected contextを検証。 |
| A06 | complete | timeoutを再送せず、uncertain executionを保留する。 |
| A07 | complete | 15件のfault-injection/recovery testsでreservation、dispatch、settlement、finalize、evaluation、promotion境界を検証。 |
| A08 | complete | trusted baselineとtamper rejectionを検証。 |
| A09 | complete | final composed hashと再評価を検証。 |
| A10 | complete | telemetry failureがpromotionを阻害しないことを検証。 |
| A11 | complete | concurrent reservation/promotionの競合検証。 |
| A12 | complete | hidden/test-split contextとprotected contextのrejectを検証。 |
| A13 | complete | local diff scopeのenforcementを検証。 |
| A14 | complete | owned model-server lifecycleとsandboxのprocess-group cancellationを検証。既存processを停止しない。 |
| A15 | **B / unstarted** | opt-inのpaid live call/model downloadのみ。今回実施していない。 |

## B項目（7件）

`H02`、`H03`、`H09`、`H10`、`H11`、`H14`、`A15`。

これらを完了とするには、各実エグゼキュータ/外部接続の個別承認、固定版・ライセンス・契約試験、明示されたbudget/data/credential境界が必要。現時点では実接続を`NOT_RUN`とする。

## 検証結果

- `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` → **355 passed in 14.68s**、exit 0。
- `PYTHONPATH=src python3 examples/fake_experiment/run.py` → exit 0、`fake E2E example: PASS`（promotion、restart、rejection、hold、rollback）。
- `PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main --db <temporary> fake-demo` → exit 0。
- `git diff --check` と `python3 -m compileall -q src tests` → exit 0。
- 実API呼出し、credential使用、GPU、Docker、モデルdownload、既存processの停止/再起動、push、merge、main変更、ブランチ切り替えは実施していない。
