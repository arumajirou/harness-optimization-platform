# GPU_LEASE_MIGRATION — Single GPU Lease Authority（Phase 2 設計と移行計画）
実装: `src/optimizer_platform/modules/runtime_reliability/lease.py` の `GPULeaseAuthority`（既存 `GPULeaseManager` は維持）。テスト: tests/unit/modules/test_runtime_reliability.py（authority 11 件、RED→GREEN、計 58/58）。

## 設計（Single Writer + 二層）
1. **排他性の真実源 = カーネル flock**（LOCK_EX|LOCK_NB、ポーリング付き timeout）。holder 終了で kernel が自動解放 → stale 化不可能。レコードは排他判断に一切使わない。
2. **JSON レコード = 識別メタデータ**: {owner, pid, start_time, boot_id, expires_at, generation, acquired_at}。audit / stale 検出 / heartbeat 用にのみ参照。
3. **generation**: 同一 boot 内のレコード continuation（+1）、前 boot レコードは generation 1 に再開（boot 跨ぎの generation 誤継続防止）。
4. **矛盾時 fail-closed**: レコードが「生存・未期限の holder」を主張するのに flock が取得可能 = レコード虚偽（pid reuse 疑い）→ `PidReusedError`。schema 不正 → `LeaseCorruptError`。`owner` キーなしの legacy/foreign レコード（loto-harness 形式）は informational として無視し、acquire が上書き。
5. **owner 束縛**: heartbeat / release は現行レコードの owner+pid（+generation）一致のみ許可。他人のレコードへの操作は拒否。release = 保持中ハンドルでレコードを truncate（inode 保持・unlink 競合窓を閉じる — judge round-2 N3）し、close 時に flock 解放（ロックファイルの「削除による修復」は禁止 — 正常解放経路のみ）。
6. **recovery race**: flock 取得の原子的性により単一 winner のみ成立（テストで race-a 単独 winner を確認）。crash（handle close のみ）後は flock 解放済み → 現行 boot のレコードから generation 継続で再取得。
7. **audit(path)（読み取り専用）**: レコード vs /proc/locks（dev major:minor hex / inode dec 実測書式）を突合。判定: free / holder-without-record / record-without-holder / consistent / stale-record-live-holder / corrupt-record。

## テスト一覧（11 件、CPU のみ）
mutual exclusion + timeout / timeout 待ち失敗 / legacy stale 記録の置換 / generation 不一致 heartbeat 拒否 / crash→再取得（generation 継続）/ boot 跨ぎ再取得（generation 1 再開）/ 生存 holder 主張時の fail-closed / recovery race 単一 winner / 未知 owner の heartbeat+release 拒否 / audit stale-record-live-holder / audit consistent・free・空ファイル。

## 本番移行計画と BLOCKED 根拠
移行対象: gpu_0.lock（loto-harness FileResourceLeaseManager）+ dedicated-engine-validation/gpu.lock（Basalt 生 flock）を単一 authority 配下に統合。
**.status = BLOCKED（承認ゲート・技術制約）**:
1. Basalt のロック設計（生 flock・レコードなし）の変更には公式実装の確認が必要。変更は GPU モデル停止を伴い、現行スタックは本エージェント自身の推論基盤（無停止必須）→ 現行環境での実施禁止。
2. loto-harness `FileResourceLeaseManager` は別リポジトリ（loto_forecast_platform）所有・読み取り専用ポリシー。単一 writer 化には loto 側の変更承認が必要。
3. router（19091 patched llama-swap-recovery）の lease 統合は本番変更 → 承認ゲート。
**承認時の移行手順（候选）**: (a) 各 GPU リソースにつき authority ラッパーを 1 つだけ起.writer（single writer 原則）; (b) 既存 flock ファイルをそのまま排他層に使用（ファイル場所・書式不変、レコードのみ authority schema へ移行）; (c) 移行ウィンドウで Basalt/loto-harness のロック取得経路を authority 経由に切替（モデル停止を伴うため別承認）; (d) 切替後は audit() で consistent 判定を継続監視。ロールバック: authority を外し既存経路へ戻す（コードのみ、データ破壊なし）。