# GPU_LEASE_AUDIT — Phase 2: 全 GPU ロックの監査（読み取り専用、2027-01-01）
監査手段: `GPULeaseAuthority.audit()`（レコード vs /proc/locks クロスチェック）+ lslocks + /proc 検査。本監査はファイル一切の変更・ロックの取得・プロセス操作を伴わない。
現行 boot_id: `a5c6c160-b60c-476c-9f7e-04a7e586b88a`（変化なし）。保護スタック（本エージェントの推論基盤）: Basalt v0.12.0 = PID 3094837（親 5408、子 engine 3106157）が 127.0.0.1:19214 で稼働、GPU 15186/16303 MiB・util ~97%。監査中も無停止・無干渉を確認。

## 監査対象テーブル（実測値）
| lock | 実 path | dev:ino | uid/mode | レコード holder（pid / start / boot / 期限） | flock holder（/proc/locks） | heartbeat | 解放条件 | 判定 |
|---|---|---|---|---|---|---|---|---|
| gpu_0 lease | ~/.local/state/loto-harness/leases/gpu_0.lock | 259:8 / 49718405 | 1000 / 600 | pid 2054019, start_ticks 1217097, boot `bc0a2fb0-…`（≠現行）, released_at 2026-12-23T16:14:53Z | tid 3094839（終了済み）= lslocks tgid 3094837（Basalt） | なし | kernel が holder 終了時に自動解放。レコードは holder により再書込なし | **stale-record-live-holder** |
| delegated-slot | ~/.local/state/loto-harness/leases/gpu_0_delegated-slot.lock | 259:8 / 49676316 | 1000 / 600 | pid 1959097, released_at 2026-12-13T05:58:14Z, boot_id フィールドなし | なし（/proc/locks エントリなし） | なし | レコードのみ（解放済み記録） | **record-without-holder** |
| Basalt 検証 lock | ~/.local/state/dedicated-engine-validation/gpu.lock | 259:8 / 47097571 | 1000 / 600 | レコードなし（0 バイト、生 flock） | tid 3094840（終了済み）= lslocks tgid 3094837（Basalt） | なし | kernel 自動解放 | **holder-without-record** |

## /proc/locks 書式実測
`334: FLOCK  ADVISORY  WRITE 3094839 103:08:49718405 0 EOF` — major/minor はゼロパディング 16 進、inode は 10 進。audit 実装はこれに一致（`int(maj,16)/int(mnr,16)/int(ino)`）。

## 主要所見
1. **同一ファイル二重管理（核心）**。gpu_0.lock は (a) loto-harness `FileResourceLeaseManager`（loto_forecast_platform src/loto/harness/resources/leases.py: flock + 同一ファイル内 JSON レコード {resource,pid,process_start_ticks,boot_id,released_at}）と (b) Basalt の生 flock（レコードなし）の 2 スキームが混在。レコードの pid/boot は前 boot（bc0a2fb0）の解放済み loto プロセスのもので、現在の flock 保持者は Basalt 家族。レコードとカーネルロックが完全に乖離。
2. **PID 単独の信用不能**。/proc/locks の tid（3094839/3094840）は終了済みでもロックは継承 fd 経由で生存（lslocks の tgid 3094837 と乖離）。pid フィールドだけの holder 判定は誤る → GPULeaseAuthority は flock を真実源とし、レコードは識別メタ数据的位置づけ。
3. **Baseline の prior evidence**: /mnt/e/env/harness/runtime-recovery-20261231/gpu/192k-process-lease.json に 12/31 時点の stack（router 1773469 → basalt serve.server 1773564:19217 → engine 1773608）が記録され、二重ロックパターンが現行 boot より以前から存在することを確認。
4. **heartbeat 欠落**: 3 ロックいずれも heartbeat フィードバックなし。期限（expires_at）もレコードスキーマに不在（loto-harness 形式は released_at のみ）。stale 検出は boot_id 不一致 + /proc プローブに依存。
5. **audit 実装修正 1 件**: 0 バイトファイル（生 flock）を `corrupt-record` と誤判定していた → 空/空白のみ = レコードなし（`holder-without-record`/`free`）に修正、回帰テスト追加（test_audit_consistent_and_free）。
6. delegated-slot は前 boot 以前の解放済み残骸（現行 flock なし）で即時危害なし。掃除はレコード所有者（loto-harness 側）の責務 — 本 mission はロックファイルの削除・書込を一切行わない（設計原則: 修復のための lock 削除禁止）。

## 制約・境界
- loto-harness / Basalt のロック設計変更は他リポジトリ（読み取り専用）・公式実装確認必須・GPU モデル停止を伴う → 本番移行は BLOCKED（詳細 GPU_LEASE_MIGRATION.md）。
- 提供物: 監査レポート（本書）+ ライブラリ GPULeaseAuthority + 移行計画。実機 GPU テストは承認ゲートにより NOT_RUN。