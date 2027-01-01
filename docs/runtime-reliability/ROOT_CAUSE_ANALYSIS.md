# ROOT_CAUSE_ANALYSIS — Runtime Reliability (2027-01-01, 追記 18:1x JST)
調査方式: 読み取り専用実測 (journal / /proc / ss / nvidia-smi / systemd / 設定ファイル) + 既存証跡再利用
(`/mnt/e/env/harness/runtime-recovery-20261231/` の RUN_STATE.json・ROOT_CAUSE_JA.md ほか)。
推測で発行元を断定しない方針を遵守。確定度: 高/中/低。
## 実測トポロジー (2027-01-01 18:0x JST 再確認)
| Port | Process | PID/PPID | 役割 |
|---|---|---|---|
| 4010 | llama-swap (hermes-unified-token-gateway ext, shadow.yaml) | 5371/5039 | Shadow Router |
| 18081 | llama-swap (hermes-ikllama-switcher/llama-swap.yaml) | 5374/5039 | Hermes Router |
| 18083 | loto.gpu_handoff.network_gate (--router-url 18081) | 5388/5039 | Network Gate |
| 19091 | llama-swap-recovery (runtime-recovery-20261231/candidate/llama-swap.yaml) | 5408/5039 | OpenCode Router (patched) |
| 19214 | basalt serve.server (v0.12.0) + basalt --serve | 3094837←5408, 3106157←3094837 | 推論 (調査中稼働・保護対象) |
現行モデル identity: `Swift-Qwen4-35B-A3B-NVFP4.basalt`, max-context 196608 (192K), kv int8, adapter なし, gpu 0, grammar on。
GPU: RTX 5070 Ti 16GB — 15138 MiB 占有 (PID 3106157)、util 98% (調査エージェント自身の推論が稼働中 — 無停止)。
systemd user: opencode-llama-swap.service (19091, drop-in 90-runtime-recovery.conf 適用済み), beellama-manager-gateway / beellama-router-proxy 稼働。
## 項目別分析 (ミッション §3 重点調査 A–J)
### A. 2026-12-31 20:00 頃の 19091 への SIGQUIT
- 観測事実 (本セッションで journal 再検証): `12月 31 20:00:48 systemd[5048]: opencode-llama-swap.service: Sent signal SIGQUIT to main process 3503947 (llama-swap) on client request.`
- 原因確定: SIGQUIT は systemd user manager が D-Bus クライアントの要求 (StopUnit/Kill 系) を代理送信したもの。プロセス内起因ではない。
- 未確定: 要求したクライアント名は journal に記録されない (auditd 未有効)。**発行元クライアントは不明** — 推測しない。
- 確定度: 経路=高 / クライアント同一=低 (限界明記)。
- 最小修復: 将来の追跡用に auditd ルール (`-a always,exit -F arch=b64 -S kill -F a1=36` 相当) を候補として分離 (本次では変更適用しない)。C7 signals.py が journal 行を構造化記録 (SIGTERM/SIGQUIT 区別テスト追加済み)。
### B. 2027-01-01 10:00 頃の複数 Router 停止
- 観測事実 (本セッションで確定): `journalctl -b -1` に `1月 01 10:00:49 systemd-logind[4616]: The system will reboot now!` および `System is rebooting.`。boot -1 (861a5215…) は 10:00:58 に終了、boot 0 (a5c6c160…) は 10:01:45 に開始。全 runtime プロセスの起動は 10:01:58 以降。
- 原因確定: **明示的なシステム全体再起動 (logind 経由)** による systemd user 停止。Router クラッシュではなく、WSL 特有の事象でもない (カーネル 7.3.8-resolute-local、systemd[1] システムジャーナルはネイティブ Linux 再起動経路を示す)。再起動の要求主体 (セッション/クライアント) は当該 journal 行に記録されない。
- 確定度: 高 (再起動事実) / 低 (要求主体)。
- 最小修復: Boot Recovery Coordinator (boot.py) で起動後検証順序を固定化。router_health/basalt_health 失敗時の BLOCKED 動作をテストで担保 (test_boot_recovery_blocked_at_router_down)。
### C. Boot ID の変化
- 観測事実: 現行 boot_id `a5c6c160-…` (01-01 10:01:45)。journal --list-boots に 6 boot 履歴 (12-19, 12-23 x2, 12-25, 12-26, 01-01)。
- 含意: boot_id は lease の process identity キーに必須 (C3)。**実装更新**: 前 boot の lease レコードは現 boot で未期限でも回収対象 (前 boot のプロセスは存在し得ない) — test_lease_from_previous_boot_is_reclaimed / test_lease_same_owner_different_boot_not_blindly_renewed。
- 確定度: 高。
### D. 192K 通常モデルと 512K Adapter モデルの設定不一致
- 観測事実: 前 incident 証跡 (ROOT_CAUSE_JA.md): 「通常512K IDがAdapter付き構成へのalias」「通常192Kが別Runtime src参照」was 確認・修正済み。candidate config は 4 identity を分離定義 (context_length 196608/524288 metadata 付き)。
- 現行残存ドリフト: Hermes 設定の context 524288 vs ロード済み 196608 (E 参照)。C1 identity registry が名前一致を禁止し複合キーで判定。
- 確定度: 高 (証跡+実測)。
### E. Hermes と OpenCode の Router 接続先の違い
- 観測事実: Hermes config.yaml: `base_url: http://127.0.0.1:19091/v1` (OpenCode Router!) + `context_length: 524288`。OpenCode opencode.json: default `local-512k/swift-selected-harness-512k` baseURL 19091。18081 (Hermes 名目の Router) は現在 client 設定から参照されていない。
- 原因: client 設定の履歴的乖離 (ドリフト)。単一バグではなく構成管理欠如。
- 確定度: 高。最小修復: C5 reconciliation が drift を検出 → propose_fix (backup+SHA256+candidate、自動適用しない)。実適用は承認ゲート。
### F. GPU Handoff のアンロード要求履歴
- 観測事実: network_gate (18083) は loto.gpu_handoff モジュールで 18081 router に対して動作。前 incident 証跡 lease-locks.txt (45K) に lock 履歴。
- 未確定: 本次調査では network_gate の内部アンロード要求ログを未走査 (loto tree は read-only 制限下)。**履歴の完全な復元は未実施** — 不明と記録。
- 確定度: 低 (未調査)。最小修復: GPU Lease Manager (C3) が全 GPU 操作の単一入口になるよう統合すれば、将来の要求は lease 記録で追跡可能。
### G. Basalt のロード・アンロード反復
- 観測事実: 前 incident ROOT_CAUSE_JA.md: doSwap WaitReady 96分滞留 + health がロード中に 200 を返す欠陥を確認・修正済み (patched router: WaitReady 絶対期限、3回/60秒で 60秒 circuit breaker、healthCheckTimeout 180)。RUN_STATE tests: basalt_loading 18/18, router lifecycle 8/8+8/8, candidate configs 4/4。
- 現行: loopguard.py が同一 op の短時間反復を検出 → 自動復旧停止 (Phase D)。readiness.py が「health 200 はロード中にも返り得る」_false positive_ を readiness = health AND load_confirmed で排斥 (テスト追加済み)。
- 確定度: 高 (前 incident は証跡あり、本次の再発は未観測)。
### H. 推論中の通信切断
- 観測事実: journal 12-31 19:39:40 hermes: `Stream stale for 900s — no chunks received. model=swift-qwen4-35b-a3b-nvfp4-basalt-512k` → APIConnectionError (base_url 19091)。同時刻帯に A の SIGQUIT (20:00:48) は別イベント。
- 原因候補: (1) router 側モデル停止/切替による stream 断 (G の WaitReady 滞留と整合), (2) A の SIGQUIT の結果としての router 停止。因果は未確定 (時刻が異なる: 19:39 vs 20:00)。
- 確定度: 中 (候補は整合、断定しない)。最小修復: C4 active-request protection — streaming 中の unload 拒否 + guarded_unload (lease 不在時は fail-closed)。
### I. Router と llama-server の親子関係
- 観測事実: basalt server (3094837) の PPID = 5408 (19091 router)。basalt engine (3106157) の PPID = 3094837。cgroup = opencode-llama-swap.service。
- 含意: 19091 router はモデルライフサイクルの親。router 停止はモデル杀死を意味する → SIGQUIT 追跡 (A) と Boot Recovery (B) が重要。18081/4010 は独立 router であり、両者が同時ロードすると GPU 競合 → C3 lease の存在理由。
- 確定度: 高。
### J. モデル切替時の GPU Lease 取得・解放
- 観測事実: 現行の切替は llama-swap 内蔵 (lease 機構なし)。loto gpu_handoff は network_gate 経路にのみ存在。前 incident 証跡に lease-locks.txt。
- 原因候補: lease 不在下での並行ロード要求 → VRAM 圧迫 (16GB に 15.1GB 常駐) → ロード失敗/強制終了の悪循環。
- 確定度: 中。最小修復: GPU Lease Manager (C3) — atomic acquire, owner+PID+start+boot, fail-closed。
## 因果 DAG (相関と因果の区別)
```
logind再起動(B) ──直接──> 全Router停止+Boot ID変化(C)
旧Router欠陥(G: WaitReady滞留+health誤報) ──> ロード要求滞留 ──候補──> stream断(H)
client設定ドリフト(D/E) ──> 誤 identity 要求 ──> router 切替誘発 ──> VRAM圧迫(J) ──> load失敗
外部D-Bus要求(A) ──> SIGQUIT ──> router停止 ──> (I: 親子) モデル杀死 ──> H
```
確定エッジ: B→C, G→滞留, A→router停止経路, I (構造)。候補エッジ: D→J, G→H, J→load失敗 (未確定、推測で修復しない)。
## 本セッション新規観測 (18:0x JST)
- `loto7-nf-model-registry.service` が 18:00:42 に失敗 (Failed to start) — runtime stack 外だが honest record として記録。原因は未調査 (loto 側 timer)。
- 現行モデルは adapter なしの素の 192K identity (D の分離方針と整合)。Hermes 524288 drift は残存 (E)。

## 2027-01-02 code/evidence reassessment

The boot coordinator's caller-overridable order was a control-plane defect, not a new production load/unload root cause. It is now constrained to the canonical nine checks and regression-tested. No new production evidence was collected; the lifecycle causes and uncertainties above remain unchanged.
