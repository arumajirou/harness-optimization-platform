# Unified Local Model Gateway — 監査・統合手順・運用ポリシー

状態: **統合実施済み（設定適用 + 検証済み）、ライブ推論テストは GPU 所有権待ち**
作成: 2026-12-31 JST / worktree: `feat/unified-model-gateway`（base `226920d` = origin/main）
証拠: `var/runs/gateway-20261231/`（registry / findings / staging / matrix / SHA256SUMS）

## 1. 現行アーキテクテクチャ監査（実測）

| コンポーネント | 実測状態 | 役割 |
|---|---|---|
| llama-swap `127.0.0.1:19091`（pid 3103851, config `r06-r09-recovery-b73muuot/llama-swap.192k.yaml`） | **稼働・114 モデル登録** | 共有 OpenAI 互換ゲートウェイ（OpenCode エイリアス一覧・status 付き） |
| OpenCode `~/.config/opencode/opencode.json` | provider local-128k/192k/256k/512k（+swift-local/muse-local）→ 19091、既定 `local-512k/swift-qwen4-35b-a3b-lora-opt-...-512k` | 正典カタログ（canonical） |
| DSH `~/.dsh/settings.yaml`（v0.1.0-rc.7, web profile pid 5938:3080） | llm-pi-ai.providers: 19091 4 グループ + **外部** 18081/18083/18084/18136（後者は死ポート） | エージェント（Web UI 3080 は推論端点ではない） |
| Hermes `~/.hermes/config.yaml`（v0.20.4） | providers local-128k..512k → 19091（`X-Local-Context-Group` ヘッダ、`discover_models: false`、手動リスト） | エージェント |
| 18081/18083 | Hermes 用 llama-swap（hermes-ikllama-switcher）+ loto gpu_handoff プロキシ（18083→18081） | 無関係サービス（保持・対象外） |
| 18084 / 18136 / 18085 | **リッスンなし（死ポート）** | DSH 設定の stale プロバイダ（バイト保持で残置） |
| 17200 | beellama gateway（カタログ空） | 対象外 |
| GPU | RTX 5070 Ti 16GB・単一インスタンス運用（llama-swap スワップ） | 排他スケジューリング对象 |

**ベンチマークキャンペーン（adapter-campaign-20261231-073104）**: 07:39:06 に MODEL_CHANGED（外部クライアントが router 経由で lora-opt を要求 → VRAM スワップ）を検出し **ABORTED_SERVICE_UNTOUCHED**（0/72、設定ハッシュ 5 件 UNCHANGED、restore 義務なし）。本統合の変更はキャンペーン終結 + 復元検証後に実施（mission §4 遵守）。

## 2. 提供物（この worktree）

- `src/optimizer_platform/modules/model_gateway/` — domain（registry/secret scan）、analysis（ギャップ検出）、syncplan（chunk 保持 staging + バックアップ + gated apply + rollback）、matrix（受入マトリクス）、gpu（排他判定）
- `src/optimizer_platform/integrations/model_gateway/sources.py` — opencode/DSH/Hermes/router リーダ（fetch 注入・ハッシュ記録・値の捏造なし）
- `src/optimizer_platform/interfaces/cli/model_gateway.py` + `scripts/model_gateway.py` — CLI
- テスト: unit 33 + e2e 3（TDD、RED 実測）; フルスイート **660 passed / 5 skipped / exit 0**、ruff・mypy clean（ pins ruff 0.17.8 / mypy 2.5.0）

### CLI（読み取り既定、apply のみ変異）

```bash
.venv/bin/python scripts/model_gateway.py build    --output var/runs/gateway-20261231/registry.json
.venv/bin/python scripts/model_gateway.py analyze  --output .../findings.json
.venv/bin/python scripts/model_gateway.py stage    --output-dir .../staging --timestamp <ts>
.venv/bin/python scripts/model_gateway.py gpu-status
.venv/bin/python scripts/model_gateway.py matrix   --output .../acceptance-matrix.json
.venv/bin/python scripts/model_gateway.py apply    --app dsh|hermes --approve --output-dir .../staging --timestamp <ts>
.venv/bin/python scripts/model_gateway.py rollback --app dsh|hermes --output-dir .../staging
```

## 3. 正規レジストリと同期結果（実測 2026-12-31 08:45-09:0x JST）

- build（apply 前）: 296 entries（opencode 139 / router 114 / dsh 33 / hermes 10）、hash `91898694...`
- build（apply 後）: **502 entries**、hash `a365f374...`、loaded = `swift-qwen4-35b-a3b-lora-opt-...-512k`（外部クライアント所有）
- 同期: DSH +103 / Hermes +103（gateway 正典 113 モデルを両アプリへ）。**外部プロバイダ（18081/18083 等）はバイト単位保持**、agent-default（DSH local-192k/swift-seppia-192k、Hermes custom:local-192k/swift-seppia-192k）不変。
- 検証: DSH `dsh --profile web --dump-config` exit 0（497 行合成ツリー）; Hermes YAML 再パース + providers 数 19/37/27/28+1+1=113 確認。バックアップ: `~/.dsh/settings.yaml.bak-model-gateway-20261231-0845`、`~/.hermes/config.yaml.bak-model-gateway-20261231-0845`。

## 4. 検出ギャップ（analyze、apply 後）

| kind | 数 | 内容 | 処置 |
|---|---|---|---|
| MISSING_FROM_APP | 9 | `swift-seppia-192k-ext-06/07/08`（router 登録有・3 アプリとも未登録） | **意図的に未露出**: yaml metadata が "untested" の LoRA → 未検証アダプターを選択可能にしない方針。検証後に登録 |
| STALE | 6 | `muse-glimmer-1.5-30b-exl3-2.5bpw`、`swift-eval`（opencode にはあるが router カタログに不在 → gateway で解決不可） | orphan エイリアス。ユーザー承認なく opencode.json は変更しない（候補として記録） |
| DUPLICATE_ALIAS | 13 | DSH `local-router` と `local-openai`/`glm53-local` の跨プロバイダ重複（qwen38/glm53 系、外部ポート） | 外部エンドポイントのユーザー設定 → 保持。レポートのみ |

## 5. GPU 排他ポリシー（gpu-status / `modules/model_gateway/gpu.py`）

判定順序: (1) `adapter-campaign*` unit が active → キャンペーン所有、(2) 同時加载エンジン/プロセス >1 → contention、(3) 外部クライアントの加载モデルあり → not free、(4) 所有不明プロセス → 同定まで not free、(5) 上記なし → free。lease ファイル（`~/.local/state/loto-harness/leases/gpu_0.lock` 等）は所有の記録として報告。単一 16GB カード = 推論ワークロード 1。アプリを複数開いても、モデル要求は llama-swap の単一スワップに直列化される（これが 07:38 のキャンペーン中断原因）。**運用規則: 推論テスト/キャンペーン実行中は、他アプリのモデル要求を止めるか、専用窓（全クライアント終了）を使う。**

## 6. 受入マトリクス（`var/runs/gateway-20261231/acceptance-matrix-post-apply.json`）

- 行: swift-base(11) / swift-lora(41) / muse-base(9) / muse-adapter(36) / nano-base(4) / nano-adapter(0)
- discovery: 5 target × 3 アプリ PARTIALLY_VERIFIED（登録実測・ライブ照合待ち）、nano-adapter NOT_APPLICABLE
- inference/tool/streaming/runtime identity/adapter applied: **BLOCKED（ライブ未実行 — GPU を外部クライアントが所有）**
- context: per-model apps 間一致 PARTIALLY_VERIFIED
- 規則: 静的データから VERIFIED は生成しない。ライブ結果は `matrix --live-results '["app","target","col"]="{"status":"VERIFIED","evidence":"..."}"'` で昇格。

### ライブテスト手順（GPU が空いてから、1 モデルずつ）

```bash
.venv/bin/python scripts/model_gateway.py gpu-status   # free=true を確認してから
# ゲートウェイ直接（OPENAI 互換）:
curl -s http://127.0.0.1:19091/v1/chat/completions -H 'Content-Type: application/json' \
  -d '{"model":"<model_id>","messages":[{"role":"user","content":"ping"}],"max_tokens":16}'
# 各アプリ: OpenCode は model ピッカー、DSH は settings の provider/model、Hermes は `hermes model` / `hermes -m <id>`。
# 応答の model フィールドと要求 ID の一致、tools/stream/JSON mode、長文コンテキストを順に確認し
# matrix --live-results でセルを更新 → 証拠を var/runs/ に保存 → SHA256 追記。
```

## 7. ロールバック（検証済み手順）

```bash
.venv/bin/python scripts/model_gateway.py rollback --app dsh   --output-dir var/runs/gateway-20261231/staging
.venv/bin/python scripts/model_gateway.py rollback --app hermes --output-dir var/runs/gateway-20261231/staging
# または手動: cp ~/.dsh/settings.yaml.bak-model-gateway-20261231-0845 ~/.dsh/settings.yaml 等
```

## 8. 残ブロック

1. ライブ互換テスト（§12 の 12 項目 × 3 アプリ）: GPU 外部クライアント所有 → 専用窓が必要（未実行を BLOCKED として記録）。
2. 72-config ベンチマークキャンペーン再実行: 同上（全クライアント停止の窓）。
3. EXT-06/07/08 adapter 検証、orphan エイリアス整理、DSH duplicate 整理: ユーザー承認待ち。
4. DSH 実行中 web プロセスへの反映には DSH 再起動が必要（設定は次回起動から）。
## 9. エージェントフレット修復(2026-12-31b、ornith15/ornith35b インシデント)
状態: **設定適用済み + 検証済み(CPU)、ライブ推論は GPU 所有権待ち(§8 と同じ)**
証拠: `var/runs/gateway-20261231b/`(desktop-state pre/post、registry、findings、staging、apply-*.out、repair、SHA256SUMS)

### 9.1 根本原因(実測)
1. `ornith15-agent64k` は 8 月に Desktop で選択され、(a) localStorage composer キー、(b) state.db セッション `20260829_000344_20933b` の `model_config`、(c) config.yaml の provider として永続化。:18136 サービスは死ポート。
2. 12-31 朝の同期は **main config のみ** rewrite。`~/.hermes/profiles/*/config.yaml`(15 プロファイル = Desktop の 16 エージェント)は未カバー → Agent Settings 一覧が BeeLlama 世代(17200/17205/1234/59999/17134)に残留。
3. Desktop の stale pick クリアガード `manualPickRemoved()`(apps/desktop/src/lib/model-options.ts)は **call site ゼロのデッドコード**。provider 消失時の自動回復が存在しない。
4. 冷たい resume は保存セクションの provider で agent を再構築 → `hermes_cli/auth.py:2166` の `AuthError: Unknown provider` → `tui_gateway/server.py:2476` が `agent init failed: ...` を emit。transcript-tail が composer キーへ ornith15 を書き戻す交差書き込みを leveldb で実測。
5. GUI のモデル一覧(chat picker)は model.options(=config providers)由来で健全 = 「見えているが選択が失敗する」の分離を確認。**発見と解決は別経路**という受入基準そのもの。

### 9.2 追加実装(TDD、スライス 7-11)
- sources: `read_hermes_desktop_selection`(leveldb べたスキャン、Chromium value デコード、WAL 優先、provenance sha256)、`read_hermes_sessions`(state.db ro、model_config JSON)、AppSnapshot + `provider_ids`/`top_level_context`/`top_level_base_url`。
- analysis: `DESKTOP_STALE_PICK` / `UNRESOLVABLE_SESSION` / `DEFAULT_PROVIDER_UNKNOWN` / `DEFAULT_MODEL_UNREGISTERED` / `CONTEXT_SETTING_MISMATCH` / `DEAD_PROVIDER`(liveness は注入式、純ロジック維持)。プロファイルスナップショット(`hermes:<name>`)を等価チェック。
- syncplan: 正典グループを **router カタログ照合の valid のみ**に filter(stale は機械的所有チャンクから除去、`models: {}`/`models: []`)。`model:`/`agent-default-model` の default 修復(静的に解決不能な場合のみ決定論的リマップ: main default → opencode default → 先頭グループ)。機械チャンク内の不明 scalar(`default_model` 等)は regeneration でも保持(秘密値はスキップ)。`hermes:<profile>` の staging/apply/rollback を main と同一の gate 付き仕組みで適用。
- CLI: `desktop-state`(読み取り専用、16 エージェントの default 健全性 + composer pick + session 集計 + liveness)、`repair-sessions`(dry-run 既定、--approve で SQLite online-backup 後リマップ、message/履歴/解決可能なバインド不変)。
- テスト: 新規 40(unit 32 + e2e 8)。フルスイート **700 passed / 5 skipped**、ruff・mypy(7 files)clean。

### 9.3 実データ適用結果(timestamp 20261231-1000)
- apply 17/17(dsh、hermes main、profile 15)+ バックアップ 17 + state.db backup 1(integrity ok)。
- 正典 111 モデル(114 router − EXT-06/07/08 未検証)= 全 16 エージェントへ配布。legacy/外部プロバイダはバイト保持(死ポート 17205/1234/59999/17134/18136/18084 も REPORT のみ、自動削除なし)。
- default 修復 5: llm-orchestrator(`ornith35b_apex_64k_s1` 未登録 + 59999 死)、local-renderer/script-writer/video-director/video-reviewer(0 model プロバイダ)→ いずれも `local-128k/muse-selected-hermes-128k`(main の現行 default)。解決可能な default(ornith35b_mtp 等)は **意図的に保持**(ユーザー選択。17200 は alive だがカタログ空のため推論は GPU 窓で要検証)。
- repair-sessions: 56 バインドをリマップ(ornith15 セッション含む)。unresolvable 56→0。ヒストリー/他キー(reasoning_config 等)保持、base_url 死バインド除去。
- post 検証: desktop-state 16/16 resolvable、dsh --dump-config 497 行 exit 0、全 YAML 再パース OK、秘密スキャン 34 ファイル NONE、opencode.json 非変更(正典方針遵守)、main hermes の `default_model: swift-selected-harness-512k` 保持。
- 残 findings(意図的、§8 方針): STALE 20(2 プロファイルの旧 custom@19091 チャンク 9+9、opencode 2)、MISSING 54(EXT-06/07/08×18、未検証 LoRA は意図的未露出)、DUPLICATE_ALIAS 13(DSH 跨プロバイダ、ユーザー判断待ち)、DEAD_PROVIDER 12(死ポート、bytes 保持)、CONTEXT_SETTING_MISMATCH 2(main 196608 vs 131072、qwen38-exl3-e2e 65536 vs 32768 — ユーザー設定値は黙って変えない)。

### 9.4 上流 Desktop への報告事項(本リポジトリの修正対象外)
- `manualPickRemoved()` がデッドコード: 永続 pick の provider がカタログから消えたケースをクリアしない(unknown provider → false の意図的仕様だが、config rewrite との連携がない)。
- transcript-tail resume が死 provider を composer へ書き戻す経路。
- `~/.local/bin/hermes-ornith-agent` / `ornith15-agent-use`: 死サービス(18136)起動を試みる stale ラッパー。ユーザー判断で削除/更新推奨(自動削除なし)。

### 9.5 残ブロック(変更なし)
1. ライブ推論/ストリーミング/ツール呼び/vision 検証: GPU 外部クライアント(lora-opt)所有 → 専用窓待ち(§6 手順)。設定反映は **アプリ承認再起動**から(再起動は未実行)。
2. 解決可能な legacy default(9 プロファイル、17200 カタログ空)の書き換え要否: ユーザー判断待ち。
3. git commit/push: 権限システム次第(参照: 朝の run で commit 拒否・add のみ可)。feature branch delivery の試行結果は RUN_LOG に記録。

## 10. スライス 12 + ロール割り当て + 残項目処理(2026-12-31c)
状態: **検証済み(CPU)、ライブ推論は GPU 窓待ち(変更なし)**
証拠: `var/runs/gateway-20261231b/`(staging2、apply2-*、desktop-state-post3、findings-post3、SHA256SUMS 86 件)
### 10.1 実装(TDD、RED 実測 6 件)
- **gateway 非正典チャンク検証**: base_url==gateway かつ canonical グループ外の provider チャンク(機械世代の `custom`@19091 等)のモデル ID を router カタログで照合し、stale を除去(provider キーとユーザー scalar は保持、全滅時 `models: {}`)。router 不在時は無検証でバイト保持(推測しない)。
- **post-sync default 評価**: default の解決判定を同期**後**のレジストリで行う(事前解決可能でも filter で消える ID は修復対象)。
- **`--agent-default NAME=PROVIDER/MODEL`**(stage/apply、反復可): プロファイル default を決定論的に上書き。未宣言 provider / 未サービス model / 未知プロファイルは ValueError で拒否(unit 3 + e2e 2)。
- 回帰: フルスイート green(TMPDIR=/tmp)、ruff・mypy 7 files clean。
### 10.2 ロール割り当て(候補 = 実レジストリ照合済み、timestamp 20261231-1100、apply 8/17 のみ)
| agent | 割当 | 根拠 |
|---|---|---|
| llm-orchestrator / harness-executor / llm-researcher | local-512k/swift-qwen4-35b-a3b-nvfp4-basalt-512k | 「Swift Qwen4 512K」= カタログの base nvfp4 変端。lora-opt は外部クライアント所有(VRAM 競合回避)のため意図的に非選定 |
| llm-reviewer | local-256k/muse-glimmer-1.5-30b-stq3.00bpw-basalt-256k | 「Muse Glimmer 30B」、256k は均衡候補(根拠はcandidates のみ、ライブ検証待ち) |
| llm-validator | local-256k/qwen4-35b-a3b-nvfp4-basalt-256k | 「独立評価モデル」= swift adapter 外の base 系 |
| llm-docs | local-256k/nemo-256k | 「Mistral 5 Nano」= nemo-* の display name(実測照合) |
- 未指定 3 プロファイル(lean-local=ornith-397b-iq1s、llm-alloy/llm-loki=ornith35b_mtp)は **保持**(静的解決可能、STALE_DEFAULT 3 件として報告)。
- 旧チャンク 2 プロファイル(desktop-harness-candidate、qwen38-exl3-e2e): stale 9+9 除去、default は local-128k/muse-selected-hermes-128k に修復。provider キーは空 models で保持(「動くプロバイダを整理のために削除しない」遵守)。
- 検証: desktop-state 16/16 resolvable、ロール 6/6 MATCH、全 YAML パース OK、秘密スキャン 34 files NONE、バックアップ 8。
### 10.3 残項目の処理結果
- **DSH duplicate 13**: 全件が外部エンドポイント(18081/18083、alive)跨ぎのエイリアス → 「有効な旧設定を保持」制約により **保持+報告**(自動整理しない)。
- **EXT-06/07/08**: router 登録ある untested LoRA → CPU では検証不能(推論=GPU)→ **意図的未露出維持**(MISSING_FROM_APP 54=3×18 apps として Constant 報告)。
- **obsolete wrappers**: hermes-ornith-agent、ornith15-agent-use、dsh-ornith-agent、opencode-ornith-agent を `~/.hermes/backups/obsolete-wrappers-*/` へ移动(可逆、README 付き)。systemd unit は未変更。hermes-ornith-ft 等は対象外(別エンドポイント、未評価)。
- **manualPickRemoved(上流 Desktop)**: 第三者ツリーのため未修正。§9.4 報告事項として維持。
- **experience_memory chmod 修正**: campaign ブランチ 39fab7a に.commit(main/#57 にも同一バグ、cherry-pick 推奨)。本 PR ブランチには持ち込まない(最小差分原則、CI は ubuntu で green)。
### 10.4 マージ要求への注記
- PR #58: CI green(d6616d6 時点)+ 本スライスの追加 commit は push 権限待ち。ライブ受入(再起動永続性/推論/ストリーミング/ツール呼び/キャンセル/vision/セッション復旧)は GPU 専用窓で未実行 = BLOCKED 記録維持。

## 11. ライブ受入(swap-free、2026-12-31c)
エンジンが本オーケストレータの推論基盤(lora-opt loaded)であるため、**ロード済みモデル ID のみ**で実施(スワップ 0、エンジン非停止、loaded 不変を 3 回確認)。結果: プロバイダ解決/エージェント初期化(main+profile)/送信 model ID 完全一致/テキスト推論/ストリーミング(エンジン層 SSE 16 chunks)/ツール呼び出し(/etc/hostname 実値一致)/API 層キャンセル(切断後もエンジン健全)/破綻セッション復旧(resume 1秒、init のみ)= **検証済み 7**、実モデル選択 GUI 操作=**部分検証**(キャプチャ不可+スワップ事故リスク)、Vision=**ブロック**(エンジン --vision 無、HTTP 400 明示)、再起動時永続=**データ層検証済み・アプリ再起動保留**(ランチャー BeeLlama preflight 17201 死ポート + ユーザーインスタンス稼働中)。matrix swift-lora: hermes_inference/runtime_identity/streaming=VERIFIED 昇格(`var/runs/gateway-20261231c/acceptance-matrix-live.json`)。発見: opencode catalog の lora-opt tool_call=false はライブと矛盾(正典は非改変、判断待ち)。Phase 4(76-config)は exclusive 強制不可のため未開始(§9.5  Blocker 1 に統合)。
