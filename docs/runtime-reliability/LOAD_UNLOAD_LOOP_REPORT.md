# LOAD_UNLOAD_LOOP_REPORT — 19214 load/unload churn の実測記録（読み取り専用フォレンジック）

**観察日時**: 2027-01-01 18:44–18:47 JST（Mission 実施中・本エージェントが観察者）
**対象**: Basalt v0.12.0 `swift-qwen4-35b-a3b-nvfp4-basalt-192k.json` @ 127.0.0.1:19214、親 = llama-swap-recovery PID 5408（`/mnt/e/env/harness/runtime-recovery-20261231/candidate/llama-swap.yaml`）

## 1. 実測時系列（ss -ltnp サンプル、読み取りのみ）

| 時刻 | 19214 listener | 備考 |
|---|---|---|
| 〜18:28 | pid 3094837（旧チェーン 5408→3094837→3106157） | ミッション開始時の保護スタック |
| 18:44 | pid 3195188（一時的）→ 3200156（親 5408、elapsed 16s） | 3094837 は不在 |
| 18:46:12 | pid 3208528 | |
| 18:46:15–18:46:39 | **DOWN（30 秒超）** | 3 秒間隔 10 サンプル中 9 件 down |
| 18:47 頃 | pid 3214760 | 再出現 |

PID は 30–60 秒間隔で入れ替わり、 listener 欠落窓も発生。全モデルが router `/v1/models` で `status: unloaded`（swift-basalt-v012-plain 含む）。router 設定: `healthCheckTimeout: 180`、各モデル `ttl: 0`。

## 2. 解釈（正直・推測と事実を分離）

- **事実**: 親プロセスはすべて llama-swap-recovery (5408)。すなわち churn はルーターのロード／アンロード判断による。本エージェントの操作（worktree のテスト・文書・git・計測）はサービス／プロセス／lock へ一切書き込み・再起動していない。
- **仮説（未確定）**: (a) ルーターの idle evict + オンデマンド再ロードの通常動作（並行セッション＝実装+Judge の推論需要でスワップが頻発）; (b) healthCheckTimeout 180s 内の readiness 未達による再起動ループ。区別にはルーターログの読み取り調査が必要（次節）。
- **影響**: 推論レイテンスパイク・一時的な 502 窓。本エージェントのセッションは継続（キューイングで耐えた）。データ損失なし。

## 3. ミッションとの関係

- 本現象は Phase D loop guard（circuit breaker・retry budget・load/unload loop 検出器）と C4（active-request 保護）が設計対象とした「無境界な load/unload 循环」の実環境例。
- 検出器は `loopguard.py` に実装済み（テスト済み）。**本番ルーターへの配線は未実施**（承認ゲート・T17 BLOCKED）— 未配線を未実装と報告しない。
- GPU lease の単一 authority（T06）が導入されれば、スワップ判断の排他与信性が向上する（設計: GPU_LEASE_MIGRATION.md）。

## 4. 不介入宣言

観察・記録のみ。Basalt/Router の停止・再起動、lock への書き込み、設定変更は行っていない（ミッション §10 絶対禁止遵守）。保護スタックの可用性は観察時点で維持（GPU 使用 ~95%、セッション継続）。

## 5. 推奨（承認後に実施）

1. ルーターログ（llama-swap-recovery journal）の読み取り調査で hypothesis (a)/(b) を確定。
2. `ttl`/idle 設定と healthCheckTimeout の整合確認（設定変更は承認ゲート）。
3. loop guard の本番配線は DEPLOYMENT_PLAN.md の承認後。

## 6. 2027-01-02 lifecycle test status

The 15 requested live lifecycle scenarios (repeat same-model requests, concurrent sessions, active unload, requests during unload, client disconnect, router timeout, engine crash, lease-holder crash, stale heartbeat, adapter switching, duplicate identity, recovery during concurrent requests, watchdog restart race, repeated timeout/retry, and partial load failure) were **NOT_RUN** against production. Existing CPU unit tests cover selected isolated contracts only; they do not establish end-to-end router/engine/VRAM lifecycle safety. GPU and production access remain gated.
