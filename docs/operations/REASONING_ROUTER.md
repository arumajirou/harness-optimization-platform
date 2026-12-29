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
| HYBRID | 計算+意味/検証の混合 | python_reason |

`RoutingContext` は利用可能なツール、残トークン、残時間を渡す。ツールが
利用できないモードは安全な NATIVE_DEEP に強制的にフォールバックする
(**Python を強制しない、ホスト Python にフォールバックしない**)。
低信頼度(confidence < 0.34)は model_assisted=True として NATIVE_DEEP に
倒す。全 decision は `auto_enabled=False`(実行有効化は呼び出し側の決定)。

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

**インストール手順(提案・未実行)**:
1. `modules/reasoning/` を既存 checkout に配置(新規ファイルのみ、既存 plugin は不変)。
2. thinking-depth plugin の `decide()` 冒頭に、初回呼び出し時のみ
   `route(text, ctx)` の `budget` を初期値として使う分岐を足す(任意)。
3. `python_reason` ツールは既存 plugin が提供するため追加不要。

**ロールバック手順(提案・未実行)**:
1. `modules/reasoning/` の新規ファイルを削除(既存 plugin は元から不変)。
2. thinking-depth plugin を変更した場合のみ、変更前のバックアップへ戻す。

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