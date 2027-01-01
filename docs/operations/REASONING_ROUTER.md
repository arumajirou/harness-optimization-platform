# 統合適応推論コントローラ(Task Packet: unified-reasoning-controller)

状態: **提案・準備のみ。本番自動有効化なし**(未検証機能の本番自動有効化禁止)。
GPU 検証は未承認のため、ベンチマークは `configs/experiments/reasoning_router/arms.toml` まで準備して停止。
既存の thinking-depth / python-reason / context_guard plugin は変更していない(読み取りのみ)。

## 1. 既存実装の監査結果(Phase 1)

| 能力 | 状態 | 所在 |
| --- | --- | --- |
| thinking-depth(適応予算) | 実装済み(plugin) | `~/.config/opencode/plugins/thinking-depth/index.ts` |
| python_reason(隔離実行) | 実装済み(plugin) | `~/.config/opencode/plugins/python-reason/index.ts` |
| context-mode | 実装済み(外部 plugin) | `context-reduction-20261226/.../context-mode` |
| context_guard | 実装済み(plugin + repo) | `~/.config/opencode/plugin/context_guard.js` + `interfaces/cli/context_guard.py` |
| 決定論的タスクルーティング | 部分実装→本ブランチで完成 | `modules/reasoning/router.py`(7モード) |
| 外部記憶 | 実装済み | `integrations/experience_memory/*` + `modules/reasoning/memory.py` |
| ツールエラー復旧 | 部分実装→本ブランチで完成 | `modules/reasoning/recovery.py` |
| 推論ベンチマーク | 実装済み | `results/20261229-*` + `integrations/thinking/*` |

## 2. 統合ルーティング(Phase 2)

`modules/reasoning/router.py` は 7 モードを決定論的に分類する:

| モード | 契機 | 必要ツール |
| --- | --- | --- |
| NATIVE_SIMPLE | 小的な四則演算の正则 | なし |
| NATIVE_DEEP | 説明・設計・責務・判断・要約 | なし |
| PYTHON | 計算・個数・確率・素数・組合せ・DP・探索 | python_reason |
| SHELL | ファイル・ログ・ディレクトリの読み取り調査 | shell |
| MCP | GitHub・PR・Issue・remote・branch | mcp |
| MEMORY | 過去の失敗・記録・経験の想起 | memory |
| HYBRID | 計算+意味/検証、または SHELL+MCP 等の非数値混合 | アクティブカテゴリのツールの和集合 |

`RoutingContext` は利用可能なツール、残トークン、残時間を渡す。
decision は `required_tools`（モードが実際に必要とするツール。HYBRID は
アクティブカテゴリの和集合で、SHELL+MCP の混合に python_reason は
要求しない）を持つ。ツールが利用できないモードは安全な NATIVE_DEEP に
強制的にフォールバックする(**Python を強制しない、ホスト Python に
フォールバックしない**)。低信頼度(confidence < 0.34)は model_assisted=True。
`classifier`（任意のモデル判定コールバック）を渡した場合のみ、モデルの
判定を有効モードとして採用する; 未指定では決定論的な NATIVE_DEEP
フォールバックが維持される（ルーター自身がモデルを呼ぶことはない）。
残時間が 5 秒未満（`TIME_BUDGET_FLOOR_S`）なら隔離 python_reason の
往復をスキップし、決定論的にフォールバックする。検証済みの過去記録
（`memory.promotable`）があるカテゴリは提案予算の上限として適用され、
未検証の記録は決して使わない。全 decision は `auto_enabled=False`
（実行有効化は呼び出し側の決定）。

## 3. 適応予算(Phase 3)

候補: 512 / 1024 / 2048 / 4096 / 8192 / 12272(`budget.py`)。
初期予算はモード別(`difficulty_map`)。thinking-depth plugin の状態機械
(失敗→増額、成功→減額、停滞→再計画)は**変更しない**。本ポリシーは
初回呼び出しの初期予算と昇格/降格規則だけを提案し、`overrides_plugin=False`
で plugin を上書きしないと明示する(競合コントローラを作らない)。

## 4. ツール選択(Phase 4)

- 意味的推論・設計 → 自然言語(NATIVE_DEEP)
- 数値計算 → 隔離 python_reason(PYTHON)
- ファイル調査 → 読み取り専用 shell(SHELL)
- リポジトリ情報 → GitHub MCP / gh(MCP)
- 検証済みの再利用知識 → 経験記憶(MEMORY)
- 実装・デバッグ → HYBRID

権限境界は維持する。`ctx_execute` の無制限許可は与えない
(`tools.py` に ctx_execute は存在しない)。

## 5. 自動復旧(Phase 5)

`recovery.py`: 同一失敗 2 回で停止、1 タスクあたり修復 5 回上限。
截断出力(`[truncated]`)と不正引数(`Invalid arguments`)を検出。
安全な操作は即停止(`mark_unsafe`)。検証済み結果の再利用と
許可ツールへの切替は呼び出し側の責務。

**実行層** (`execution.py`): `BoundedRecoveryExecutor` が上記の規則を
実際のツール呼び出しに適用する。実行前に可用性を検査し、 unavailable/
unknown ツールは `ExecutionBlocked` で拒否（ホスト実行への降格なし）。
失敗ごとに `record_failure` で回数を数え、RETRY 以外の決定が出たら実行を終了する。

## 6. 経験記憶(Phase 6)

`memory.py`: SQLite 1 ファイル。タスク分類・手法・初期/最終予算・
トークン・ツール呼び出し・失敗・時間・検証可否・モデル revision・
エンジン設定を記録。秘密情報は除去(`token=` 等を redact)。
**未検証の方針は自動昇格しない**(`promotable` は verified のみ返す)。

## 7. OpenCode 統合(Phase 9)

目的 UI: `Agent: Build` / `Thinking: Auto`。手動の Python-reason agent
切替は不要。既存 plugin の API(`ctx.session.hook("context")` で
`reasoning_budget_tokens` を設定、`ctx.tool.transform` でツール追加)は
変更していない。ルーターは純 Python モジュールであり、plugin hook から
参照できる。

**インストール手順(提案・未実行・live 変更は明示承認必須)**:
1. リポジトリの `src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter/plugin.js` を
   `~/.config/opencode/plugins/` にシンボリックリンクする(既存 plugin は不変):
   `ln -s <repo>/src/optimizer_platform/integrations/harnesses/opencode_reasoning_adapter/plugin.js ~/.config/opencode/plugins/reasoning-adapter.js`
2. 設定 options(安全な既定): `{ enabled: true, budgetWriter: "defer", python: "python3", timeoutMs: 15000, stateDir: "~/.local/state/reasoning-adapter", memoryDb: null, extraCliArgs: [] }`。
   - `enabled: false` がオンの.rollback(登録なし・状態ファイルなし)。
   - `budgetWriter: "defer"`(既定): thinking-depth が唯一の有効な予算書き込み者。adapter は提案予算のみ記録。
   - `budgetWriter: "own"`: thinking-depth が存在すれば setup が拒否(単一書き込み規則)。
3. 受け入れコマンド(mock runtime、live 変更なし):
   `node --test tests/node/reasoning_adapter.test.mjs`(12 件: 7モード/予算/権限/復旧/キャッシュ/タイムアウト/ロールバック)
   `uv run --no-sync python -m pytest -q tests/unit/integrations/test_reasoning_adapter.py tests/node` は pytest 対象外(node は別ランナー)。
4. 互換性確認: plugin 検出は `~/.config/opencode/{plugin,plugins}` の両ディレクトリと
   `{id, setup}` / `{id, server}` 両 shape を認識することを実証済み(2.6.5)。
   **ただし検出はプロジェクトに `opencode.jsonc` があることをトリガーにする**(`opencode.json` だけでは
   `opencode plugin list` が "No plugins found" を返す — 2026-12-29 実証)。

**ロールバック手順(提案・未実行)**:
1. `rm ~/.config/opencode/plugins/reasoning-adapter.js`(リンク削除のみ)。または設定で `enabled: false`。
2. 状態ファイル(任意): `rm -rf ~/.local/state/reasoning-adapter/`(監査 JSONL のみ)。
3. OpenCode を通常会話再開(サービス再読み込みは承認後にのみ)。

**latency(実測 2026-12-29)**: 決定論的 CLI 1 回あたり約 37ms(非同期 spawn)。
同一タスクは hash キャッシュで 2 回目以降 0ms(item 19)。同期 spawnSync は不使用(item 17)。

**live 設定の変更・サービス再読み込みは明示承認なしに行わない。**

## 8. 検証(固定 SHA は push 後の report 参照)

```bash
WT=<worktree>; PY=$(command -v python3)
PYTHONPATH=src "$PY" -m pytest \
  tests/unit/modules/test_reasoning_router.py \
  tests/unit/modules/test_reasoning_budget.py \
  tests/unit/modules/test_reasoning_tools.py \
  tests/unit/modules/test_reasoning_recovery.py \
  tests/unit/modules/test_reasoning_memory.py \
  tests/unit/modules/test_reasoning_language.py \
  tests/unit/modules/test_language_guard.py -o addopts='' -q
ruff check src/optimizer_platform/modules/reasoning/ tests/unit/modules/test_reasoning_*.py
mypy --ignore-missing-imports src/optimizer_platform/modules/reasoning/
```

GPU ベンチマークは未承認のため未実行(`arms.toml` の `gpu_approved = false`)。

## 9. 調査所見と進捗(2026-12-29 レビューラウンド)

**invalid_logits とプロバイダ再試行**: リポジトリ全体で `invalid_logits` の
参照はゼロ。`integrations/models/openai_compatible.py` は HTTP エラー
(4xx/5xx を含む)を即 `ModelBackendError`("request state is unknown")として
送出し、再試行しない。再試行するのは connection-refused のみ
(リクエストが受理される前)。`model_runner.py` は `retryable` でない失敗を
never blind-retry する。したがって invalid_logits 種の検証エラーは
このコードベースでは再試行されず、観測された場合もプロバイダ/ルーター
(127.0.0.1:18081)側の起因である。既存テスト
`tests/unit/integrations/test_openai_compatible.py`
(HTTP エラー 1 回試行、refused のみ再試行)がこの挙動を固定済み。
コード変更なし。

**歴史的性能との接続** (results/20261229-choose-python, 1000 trials):
r13 auto-select は baseline r00 を下回った(219/250 vs 236/250)ため、
ルーティングは「タスク冒頭の決定論的分类」のみに使い、タスク中の
LLM 自己選択は採用しない。計算系は事前決定 Python で 240 正解・平均 1.4 秒。
同一失敗停止は会話時間 13% 削減(stop-at-same-failure)→ `execution.py` の
IDENTICAL_STOP と整合。`RoutingMemory.promotable`(verified のみ)で
検証済み記録のみ次ルーティングの予算上限に反映。

**進捗**(ラウンド 2): HYBRID の必要ツール和集合、実行層 `BoundedRecoveryExecutor`、
CLI、adapter v1(観測のみ)、memory 権限、setgid 回帰テスト、モック統合テスト。

**ラウンド 3(実行統合)**:
- **plugin 検出の診断(item 3)**: `opencode plugin list` が "No plugins found" を返すのは
  cwd のプロジェクトに `opencode.jsonc` が無く、plugin サブシステムが有効化されないため。
  `opencode.json`(非 jsonc)では再発。検出ディレクトリは `~/.config/opencode/plugin/` と
  `plugins/` の両方、shape は `{id, setup(ctx)}` と `{id, server}` 両方を認識(実証)。
  `OPENCODE_CONFIG_DIR` / `XDG_CONFIG_HOME` では plugin 検出は分離せず、`HOME` 分離は
  稼働中 managed service のポート競合で失敗 → **live 分離実行は現状不可(承認境界)**。
- **invalid_logits の実証拠(item 15)**: `~/.local/share/opencode/log/opencode.log` に 12 件
  (2026-12-25/26)。プロバイダは **HTTP 200 の本文**に
  `{"error":{"type":"server_error","code":500,"message":"generation failed: invalid_logits"}}`
  を返し、opencode は `AI.Error.Provider` → "Failed to drain Session" /
  "background compaction failed"。背景 compaction が同一の決定論的エラーを
  数回にわたって再試行する(同一失敗停止なし)。リポジトリ側クライアントは
  200+error 本文を parse 失敗として扱い再試行しない。**根本原因は未確定**
  (ログにモデル相関なし、プロバイダ/ルーター 18081 側)。opencode コアの再試行方針は
  live 変更のため未修正(承認境界)。adapter の復旧上限(同一 2 回/修復 5 回)は
  ツール経路をカバー。
- **adapter v2(実行統合)**: `ctx.session.hook("context")` で 7 モード分類(非同期・
  hash キャッシュ・ピン留め CLI・env ホワイトリスト)、`budgetWriter` 単一書き込み規則
  (defer 既定 / own は thinking-depth 存在時拒否、候補 512..12272 に clamp)、
  `ctx.tool.hook("execute.before")` で可用性 enforcement(無条件拒否)、
  `"execute.after"` で復旧カウンタと telemetry、監査 JSONL(route/proposed/applied
  budget/latency/tool calls/failures/retries/language check)、`enabled`/stateDir 設定、
  構造化 content(parts)対応、未対応 API は setup が throw(fail-closed)。
  実効権限は runtime config(`opencode.json` permissions)から導出、読取失敗時は全不可用。
- **検証レベルの峻別**: implementation verified(pytest 694+ / node 12)・
  mock runtime integration verified(node shim + 実 CLI)・**live OpenCode integration
  は未検証**(分離機構不在+稼働 service、承認境界)・real model benchmark 未承認・
  production activation 未実行。