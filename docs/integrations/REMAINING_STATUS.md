# 41項目 実装・検証状況（2026-12-27）

## 結論

- 対象ブランチ: `feature/local-extended-harness-executors`、実装はPR #10でmerge済み。基準HEAD: `16c271852cad3e8b4eef7a27ecd2ca268fca0581`。
- 対象inventory: `R01–R10`、`H01–H16`、`A01–A15` の41項目。`7c16a99:docs/implementation/COMPLETION_MATRIX.md` はhistorical referenceであり、現行ブランチのcode/testsを優先した。
- 基準注記: 本表の「complete」は承認済み local 受入基準。`docs/implementation/COMPLETION_MATRIX.md` の R02/R10・H01/H04/H08/H12/H13/H15/H16・A07/A14 の "partial" は full scope 基準であり、両者は併存して矛盾しない（同 matrix 冒頭の注記を参照）。
- 承認済みのlocal subprocess/contract範囲では、**complete 40件、partial 1件、unstarted 0件**。
- 進捗は partial をちょうど `0.5` として計算する: `(40 + 0.5 × 1) / 41 = 98.78%`。
- 旧11件のpartial（R02、R10、H01、H04、H08、H12、H13、H15、H16、A07、A14）は、今回のlocal fake/contract受入範囲で完了と判定した。
- H02、H03、H09、H10、H11、H14は承認済みのlocal実エグゼキュータで実装・検証済み。残存はA15のみで、opt-inのvalidation contractまで実装したがlive証拠がないためpartialとする。fakeの拒否・永続化・mock HTTPを実接続済みとはみなさない。
- Slice 3のevaluator変更は除外した。evaluator、hidden tests、quality floor、operator policyの最適化は行っていない。
- `docs/superpowers/plans/2026-12-27-remaining-implementation.md` の31項目/A11/B20は別のhistorical planであり、この41項目表の集計とは混同しない。

## 判定の定義

- **complete**: 現行codeと、fake/local/loopback contractまたはlocal subprocessの受入テストで確認済み。実API、Docker、GPU、外部モデルダウンロードまで完了した意味ではない。
- **partial**: local fake/contractでさらに実装可能な残作業がある項目、または承認済みlocal範囲のcontractまで実装したがlive証拠がない項目（現在A15の1件）。
- **unstarted/B**: 承認済みlocal scope内で未着手の項目（現在0件）。実接続のみ残る場合も、local contractが完成していればpartialとして扱う。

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
| H02 | complete | `LocalHarnessExecutor`のSupervisor/Worker委譲、役割別費用、workspace分離をlocal subprocessで検証。 |
| H03 | complete | planner/replanの呼出し計上と費用を検証。timeout時の自動replan禁止を確認。 |
| H04 | complete | command/tool allowlistとpriorityに基づく許可ツール選択。 |
| H05 | complete | known nonzero retry、timeout時の盲目的再送防止。 |
| H06 | complete | mandatory/allowed verifier、verification order、独立verifier。 |
| H07 | complete | bounded timeout、timeout再送防止、process-group cleanup。 |
| H08 | complete | history/related files、compression、`max_chars` truncationとcontextメタデータ。memoryはH09。 |
| H09 | complete | `LocalMemory`のsave/search/forget、memory context注入、test-split/secret拒否を検証。 |
| H10 | complete | role別コマンド・費用、最大8並列、workspace分離、conflict計測を検証。 |
| H11 | complete | sequential/parallel/DAG/event-driven steps、dependency/input flow、event order、invalid graphとnested allowlistを検証。 |
| H12 | complete | verified `local` profileのみを有効化し、未検証profileはworkspace作成前に拒否。Docker等は`NOT_RUN`。 |
| H13 | complete | `allowed_paths`違反をrejectし、`revert_on_failure`で復旧。未検証の`auto_fix`は拒否。 |
| H14 | complete | fixed-version skill、trigger/false-trigger記録、version/empty-trigger検証、skill実行allowlistを検証。 |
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
| A15 | **partial（重み0.5）** | `LiveCallPolicy`のopt-in validation contractまで実装。paid live call/model downloadは個別承認・budget/data/credential境界待ちで`NOT_RUN`。 |

## B項目（unstarted: 0件、partial: A15の1件）

承認済みlocal scope内のunstarted B項目はなし。`H02`、`H03`、`H09`、`H10`、`H11`、`H14`はcomplete。

残存は`A15`のみ（partial、重みちょうど`0.5`）。completeにするには、opt-inの個別承認と明示されたbudget/data/credential境界、固定版・ライセンス・契約試験、および実際のlive証拠が必要。現時点では実API呼出しとモデルdownloadを`NOT_RUN`とする。

## 検証結果

- 標準環境: `PYTHONPATH=src python3 -m pytest tests -o addopts='' -q` → **445 passed, 3 skipped in 17.52s**、exit 0。
- Optuna/Opik環境: `PYTHONPATH=src /mnt/e/huggingface/tmp/opencode/optuna-venv/bin/python -m pytest tests -o addopts='' -q` → **448 passed in 20.87s**、exit 0。
- `PYTHONPATH=src python3 examples/fake_experiment/run.py` → exit 0、`fake E2E example: PASS`（promotion、restart、rejection、hold、rollback）。
- `PYTHONPATH=src python3 -m optimizer_platform.interfaces.cli.main --db <temporary> fake-demo` → exit 0。
- Optuna/Opik環境の `examples/executable_experiment/run.py` → exit 0、first/restart/rollbackはいずれもexit 0、`mock_model_calls=4`。
- `git diff --check` と `python3 -m compileall -q src tests` → exit 0。
- 最終review: C1/C2とI1–I6をRed→Greenで修正し、全テスト・E2Eを再検証。M1/M2はdeferredとしてledgerに記録。再reviewは実施していない。
- 実API呼出し、credential使用、GPU、Docker、モデルdownload、既存processの停止/再起動は実施していない。PR #10のpush/mergeは実施済みで、ローカルmainは切り替えていない。
