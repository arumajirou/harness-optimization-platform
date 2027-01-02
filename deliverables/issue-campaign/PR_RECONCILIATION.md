# PR Reconciliation (2027-01-03)

| PR | head | commits | 役割 | 重複/状態 |
|---|---|---|---|---|
| #65 | 35f3a049 | 4 | #57 安全修復スライスの置き換え (R01-R12) | MERGEABLE; stop/restore/evidence は #57 と重複 → #65 を優先レビュー |
| #57 | 41367cb1 | 49 | ベンチ統合大差分 | コア (7b98934) は main 済; 残差分のみレビュー; MERGEABLE |
| #59 | 21ff0702 | 18 (draft) | adaptive executor + #53 async pipeline | 実リクエスト経路統合未検証; draft のままマージ禁止 |

重複実装による PR close は禁止。merge 承認は未付与。
