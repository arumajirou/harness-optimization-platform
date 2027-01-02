# UDEO v3.0 Independent Judge

状態: **利用不可（BLOCKED_WITH_REASON）**

- 独立 Judge は実装担当（本エージェント）とは別に、固定SHA・Manifest・差分・ログ・受入条件を	read-only で評価する必要がある。
- 現環境では外部 Judge 提供手段がない。
- 代替として `scripts/udeo_campaign.py verify`（証跡整合の機械的再チェック）を実行するが、これは**独立 Judge の代替ではない**。
- したがって全体状態は VERIFIED にできず、PARTIALLY_VERIFIED または BLOCKED_WITH_REASON で報告する（ミッション §12 準拠）。