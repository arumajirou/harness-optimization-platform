# OSS実装接続計画

## 状態と根拠

この計画は7プロジェクトの実装手順を規定する。公式READMEを参照した設計であり、SDK API、commit、機能適合を実行検証したものではない。7件とも実接続完了とは扱わない。公開README上の機能とローカルで確認した契約試験を分けて記録する。現在の実証状態は [OSS_ADAPTER_STATUS.md](OSS_ADAPTER_STATUS.md)、R/H/A/OSS matrixは [COMPLETION_MATRIX.md](../implementation/COMPLETION_MATRIX.md) を参照してください。

| Adapter ID / 公式ソース | 主責務とport | 入出力変換 | 接続後の受入証拠 |
|---|---|---|---|
| strands / https://github.com/strands-agents/evals | 探索・評価、Optimizer | tunableと実験splitを渡し、候補差分と試行証跡を回収 | 2候補を共通gateで比較、再開、生成・judge費用を別計上 |
| opik / https://github.com/comet-ml/opik | 観測EventSink、任意Optimizer | 共通event IDをtraceへ、optimizer結果を候補へ | 再送の重複排除、秘密redaction、停止しても実験DBが壊れない |
| harness2 / https://github.com/google-research/harness2 | ハーネス改善Optimizer、必要時Runner | 固定親workspaceと許可surfaceを渡し、合成結果を完全構成へ | 親を不変に保ち、合成後hashを独立再評価 |
| autoharness / https://github.com/kayba-ai/autoharness | ソース・構成改善Optimizer | 隔離workspace差分と評価証跡を回収 | 範囲外変更を拒否し、中断再開を照合 |
| airbnb-aho / https://github.com/airbnb/agent-harness-optimizer | prompt/middleware探索Optimizer | benchmark bridgeでtaskと結果を変換 | benchmarkとgateを変更せず2構成比較 |
| agent-lightning / https://github.com/microsoft/agent-lightning | 将来のTraining port | rollout→学習job→checkpoint参照 | 重みhash・学習費用・環境を版管理、MVPから分離 |
| cisco-fapo / https://github.com/cisco-foundation-ai/fully-automated-prompt-optimization | chain改善Optimizer | chain設定とdatasetを渡し候補をexport | chain全体を再評価、trace費用と変更範囲を確認 |

## 共通実装手順

1. 公式URL、commit/tag、licenseと第三者利用条件、Python/Node/runtime条件をcatalogへ記録する。未確認の版は空欄とstatus=unverifiedにする。
2. SDKかCLIかを固定版で確認する。CLIはargv配列、cwd固定、timeout、stdout/stderr分離で起動する。ユーザー入力をshell文字列へ補間しない。
3. fake upstreamで契約テストを先に作る。導入前はimport不要とし、optional extraまたは隔離プロセスにする。
4. ConfigMapper、ResultMapper、CapabilityDescriptorを実装する。必須設定を渡せない場合は拒否し、黙って省略しない。
5. 全model呼出しを共通brokerへ仲介するか、検証可能なusage証跡を回収する。仲介不可・費用不明ならresearch_onlyで自動適用を禁止する。
6. 固定した小規模task集合で、同じbaseline・予算・split・verifierを使う。探索用train、候補選択validation、最終testを分ける。
7. 固定版の実パッケージを用いたoffline契約試験を実行し、別途許可された小規模live試験を行う。fake成功だけで実接続完了にしない。
8. 上流版更新時は契約試験とsnapshotを更新し、失敗版の利用を停止する。

## 推奨配置と構成契約

`integrations/optimizers/<adapter_id>/`にmapperとclient、`tests/contract/integrations/<adapter_id>/`に共通契約試験、`docs/integrations/<adapter_id>.md`に再現方法を配置する。Opik観測はtelemetryへ分離する。

設定の必須項目: adapter_id、固定版、mode、capabilities、editable_surfaces、workspace_profile、timeout、budget_profile、output_schema_version。modeはdisabled/research_only/verified。Secretsは参照名のみ。これは追加予定の契約であり現行CLIオプションではない。

## 段階と完了定義

I0: upstream契約調査 → I1: fake upstream契約 → I2: 固定版offline → I3: 許可済みlive smoke → I4: 独立評価付き昇格・復旧。ステータスはadapterごとに保持する。

最初はStrandsかOptunaの探索経路1つとOpik観測を接続する。その後Harness²、AutoHarness、AHOを同一条件で比較する。Ciscoはchain、Lightningは学習段階で追加する。全OSSを同時に入れ子実行しない。複数探索器の費用や中断を上位Experimentが一元管理する。
