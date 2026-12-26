# OSS自動最適化比較レポート

調査メモ作成日: 2026-12-26

本書は探索候補の記録であり、全候補の存在、最新機能、ライセンス、更新状況を同一基準で確認した完成調査ではない。Trending掲載や採用候補の表記は採用保証ではない。使用前にcatalogで公式URLと固定版を検証する。GitHubのユーザーページを指すgputaskman等、リポジトリが特定できていない項目は未確認。

## 結論

自動最適化プラットフォームは、単一の「Optimizer」ではなく、評価・観測・探索・実行・安全制御を分離した閉ループとして構成するのが適切である。最初の実験では、ソフトウェア開発タスクを固定評価セットとサンドボックスで実行し、品質下限を守りながらモデル、思考予算、プロンプト、ツール経路のコストを削減する。

推奨する研究用の初期スタックは、LiteLLMまたはPortkey Gateway相当の統一API、vLLM/llama.cppのローカル推論、LangfuseまたはPhoenixのトレース、DeepEval/promptfoo/Inspect AIの評価、GEPA/DSPyのプロンプト最適化、DARTの適応思考予算、OptunaまたはRay Tuneの探索制御である。これは採用確定ではなく、同一評価器で比較する候補集合である。

## 1. 役割別比較

| 領域 | 主なOSS候補 | 自動化できること | 初期評価 |
|---|---|---|---|
| 思考予算・推論深度 | DART、TokenTriage、s1 | 難易度、ドラフト一致、検証結果に応じた追加推論 | 研究価値が高い。外部テスト必須 |
| モデルルーティング | RouteLLM、LiteLLM、Portkey Gateway | タスク分類、品質・価格・可用性によるモデル選択、フォールバック | 実用性が高い。Gatewayの権限管理を検証 |
| 推論サーバー | vLLM、llama.cpp、SGLang、TensorRT-LLM、Ollama | バッチング、KVキャッシュ、量子化、投機的デコード、GPU/CPU配置 | コストとTPSの測定基盤 |
| プロンプト・システム | DSPy、GEPA、agent-opt、prompt-ops、DeepEval PromptOptimizer | 指示、few-shot、複数プロンプト、設定、コードの探索 | 評価リークと過適合に注意 |
| RAG | FlashRAG、BERGEN、Ragas、LlamaIndex、Haystack | chunk、embedding、検索、rerank、圧縮、生成の組合せ | 全体パイプラインで評価 |
| コンテキスト・メモリ | Compact Memory、各種context compression、Mem0系 | 履歴圧縮、要約、関連情報選択、トークン削減 | 品質劣化の回帰試験が必要 |
| 評価 | Inspect AI、DeepEval、promptfoo、Ragas、OpenAI Evals | タスク、エージェント、RAG、安全性、CIゲート | 開発タスクには実行可能なverifierを優先 |
| 観測・実験管理 | Langfuse、Arize Phoenix、Opik、MLflow | trace、token/cost、prompt version、dataset、A/B、rollback | 1つを基準に選びOpenTelemetry連携 |
| 汎用探索 | Optuna、Ray Tune、Ax/BoTorch、Nevergrad | HPO、Bayesian、bandit、早期停止、多目的、ブラックボックス探索 | 評価を目的関数として再利用 |
| 安全・ガードレール | NeMo Guardrails、Guardrails AI、Presidio | 入出力、ツール引数、PII、対話フロー、実行制約 | 自動変更の前後に配置 |
| コーディング評価 | SWE-bench、Terminal-Bench、Inspect AI、Coder Eval、Harbor | 実環境タスク、テスト、サンドボックス、A/B、コスト測定 | 最初の評価対象に適合 |

## 2. 重要OSSの評価

### DART

短いドラフトの一致や不確実性から、常時深い推論が必要かを判断する。研究報告では思考トークン削減を示すが、回答一致は正解の証明ではない。開発タスクではpytest、型検査、静的解析、差分検査と組み合わせる。

### GEPA / DSPy

実行トレースと評価フィードバックから、プロンプトやシステム構成を反復改善する。GEPAはプロンプト以外のテキスト成果物や設定も対象にできるため、将来的にはエージェント方針の候補生成にも使える。評価セットの固定、train/validation/test分離、変更差分の監査が必要。

### Optuna / Ray Tune / Ax

LLM専用ではないが、評価器をブラックボックス目的関数として扱える。Optunaは組み込みやすく、Ray Tuneは並列試行と早期停止、Axは制約付き・多目的・高価な評価に向く。最初はOptuna、評価実行が増えたらRay Tune、ノイズと多目的制約が複雑になったらAxを比較する。

### vLLM / llama.cpp

ローカル推論のコスト・TPS・TTFTを測る実行層。vLLMは高スループットのOpenAI互換サーバー、llama.cppは多様なハードウェアと量子化を含むローカル実験に向く。思考予算パラメータはモデルとランタイムの対応差を必ず検証する。

### Langfuse / Phoenix / Opik / MLflow

自動最適化には、トレース、コスト、評価結果、候補バージョン、採用理由を保存できる観測基盤が必要である。LangfuseとPhoenixはLLMトレース、MLflowはモデル・プロンプト・実験レジストリ、Opikは評価・観測ハブとして比較する。重複導入は避け、OpenTelemetryを共通境界にする。

## 3. 推奨アーキテクチャ

```text
Task / Agent
    ↓
Policy Controller ── Model Router ── Local or API Model
    │                    │
    │                    └─ reasoning budget / fallback / cache
    ↓
Sandboxed Execution ── tests / lint / type check / diff checks
    ↓
Evaluator ── quality floor + cost + latency + safety
    ↓
Optimizer ── DART / GEPA / Optuna / Ray Tune / Ax
    ↓
Registry ── versioned candidate + trace + approval evidence + rollback
```

## 4. 最初に自動化する対象

1. タスク難易度から低・中・高の推論予算を選ぶ。
2. ローカルモデル、安価なAPI、強いAPIを品質下限付きでルーティングする。
3. 失敗トレースからプロンプト候補を生成し、held-out評価で比較する。
4. 失敗した候補は自動無効化し、安定版へ戻す。
5. コスト、TTFT、TPS、トークン数、タスク成功率を同時に記録する。

## 5. 採用判断の基準

- OSSライセンスと依存ライセンス
- 最終更新、コミュニティ、リリース品質
- self-host可能性と外部送信の有無
- 評価セット、再現性、seed、実験状態の保存
- OpenAI互換、OpenTelemetry、Python API、CLIの接続性
- 本番での権限管理、秘密情報保護、監査、ロールバック
- GPU/CPU、モデル、データセットへの依存
- 評価器を攻略するリスクと過適合

## 6. 段階的ロードマップ

### Phase 0: 候補検証

候補のライセンス、更新状況、依存関係、API、最小実行例を確認する。GitHub Trendingは発見に使い、採用判断は公式リポジトリと公式ドキュメントで再確認する。

### Phase 1: 評価と観測

開発タスク、sandbox、テスト、静的解析、コスト計測、trace schemaを固定する。評価器がない限り自動最適化を有効にしない。

### Phase 2: Shadow optimization

DART、ルーティング、GEPA、Optunaを候補として並列評価する。本番経路は変更せず、品質とコストの差を測る。

### Phase 3: 自動適用

品質下限、コスト改善、回帰なし、安全性、信頼区間を満たした候補だけを自動有効化する。直前の安定版と監査ログを保持する。

### Phase 4: 拡張

RAG、コンテキスト圧縮、メモリ、ツール選択、サブエージェント構造、オンライン実験へ拡張する。

## 7. 注意点

- LLM-as-judgeだけで品質ゲートを構成しない。
- 最適化データと最終テストデータを混ぜない。
- モデルルーターが安価なモデルへ寄りすぎて品質を壊さないよう、品質下限をハード制約にする。
- プロンプト最適化はベンチマークへの過適合を検査する。
- GatewayはAPIキーと管理権限を集中させるため、脆弱性対応と最小権限を必須にする。
- 研究コードの評価値をそのまま本番効果として扱わない。

## 参考リンク

- [DART](https://github.com/js-lee-AI/DART)
- [GEPA](https://github.com/gepa-ai/gepa)
- [DSPy GEPA](https://github.com/stanfordnlp/dspy)
- [agent-opt](https://github.com/future-agi/agent-opt)
- [RouteLLM](https://github.com/lm-sys/RouteLLM)
- [vLLM](https://github.com/vllm-project/vllm)
- [Optuna](https://optuna.readthedocs.io/en/stable/)
- [Ray Tune](https://docs.ray.io/en/latest/tune/index.html)
- [Ax](https://github.com/meta/Ax)
- [Nevergrad](https://github.com/facebookresearch/nevergrad)
- [MLflow Prompt Optimization](https://www.mlflow.org/prompt-optimization/)
- [FlashRAG](https://playbigdata.ruc.edu.cn/dou/publication/2025_WWW_Demo_FlashRAG.pdf)
- [NeMo Guardrails](https://github.com/NVIDIA/NeMo-Guardrails)

## 8. GitHub Trending・関連リポジトリの追加枠

GitHub Trendingは日次で変動するため、固定ランキングではなく「発見ソース」として台帳に取り込む。各候補は、公式リポジトリ、README、ライセンス、リリース、依存関係、セキュリティ履歴を確認してから採用候補・研究候補・除外候補へ分類する。

### 現時点で追加するトレンド候補

| リポジトリ | 役割 | 自動最適化との関係 | 判定 |
|---|---|---|---|
| [stablyai/orca](https://github.com/stablyai/orca) | 複数コーディングエージェントの並列オーケストレーション | 並列探索、候補比較、ワークツリー分離 | 研究候補 |
| [NVIDIA/NOCA](https://github.com/NVIDIA/NOCA) | デスクトップ、ブラウザ、端末を操作するコンピュータエージェント | 実環境タスク評価、ツール経路最適化 | 研究候補・安全審査必須 |
| [BerriAI/litellm](https://github.com/BerriAI/litellm) | 多数のLLMを統一APIで呼ぶゲートウェイ | ルーティング、フォールバック、費用制御 | 採用候補・セキュリティ審査必須 |
| [nextlevelbuilder/ui-ux-pro-max-skill](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) | エージェント用スキル | スキル差し替え、評価、再利用可能な方針 | 研究候補 |
| [google/skills](https://github.com/google/skills) | Google製品向けエージェントスキル | ツール・スキルの品質評価と選択 | 研究候補 |
| [anthropics/skills](https://github.com/anthropics/skills) | コーディングエージェント向けスキル | スキル候補の回帰評価、トリガー評価 | 研究候補 |
| [earendil-works/pi](https://github.com/earendil-works/pi) | 統一LLM API、エージェントループ、TUI、コーディングCLI | 実行ランタイムと制御ポリシーの比較 | 研究候補 |
| [CopilotKit/OpenBot](https://github.com/CopilotKit/OpenBot) | セルフホスト可能なエージェントワークスペース | UI、ワークフロー、実行観測 | 研究候補 |
| [firecrawl/firecrawl](https://github.com/firecrawl/firecrawl) | Web取得、SDK、MCP | 検索・外部情報取得の品質とコスト最適化 | 採用候補 |
| [MervinPraison/PraisonAI](https://github.com/MervinPraison/PraisonAI) | Pythonマルチエージェントフレームワーク | エージェント構造と役割分担の探索 | 研究候補 |
| [kalil0321/reverse-api-engineer](https://github.com/kalil0321/reverse-api-engineer) | Webから型付きAPIクライアントを生成 | ツール定義の自動生成と検証 | 研究候補・安全審査必須 |
| [gputaskman](https://github.com/gputaskman) | GPUタスク・KVキャッシュ観測系の新規候補 | GPU資源、KVキャッシュ、推論コストの最適化 | 要リポジトリ確認 |

### 既存候補と統合する関連グループ

- Coding agents: OpenHands、SWE-agent、OpenCode、Aider、Continue、PraisonAI、Orca、Pi、Codex/Claude系スキル。
- Agent frameworks: LangGraph、AutoGen、CrewAI、PydanticAI、Haystack、LlamaIndex、Semantic Kernel。
- MCP and tools: MCP SDK、MCP Toolbox for Databases、Firecrawl MCP、各種MCP gateway。
- Memory and context: Mem0、Letta、Hindsight、Compact Memory、context compression系。
- Search and RAG: FlashRAG、BERGEN、Ragas、ColBERT、LlamaIndex、Haystack、Qdrant、Weaviate、Milvus、Chroma。
- Eval and benchmarks: Inspect AI、DeepEval、promptfoo、Ragas、SWE-bench、Terminal-Bench、Harbor、Coder Eval、SkillsBench。
- Inference: vLLM、llama.cpp、SGLang、TensorRT-LLM、Ollama、Xinference、TGI。
- Routing and gateways: LiteLLM、Portkey Gateway、Langfuse AI Gateway、RouteLLM、Semantic Router。
- Optimization: Optuna、Ray Tune、Ax/BoTorch、Nevergrad、GEPA、DSPy、MIPRO、ProTeGi、Prompt-Ops。
- Observability: Langfuse、Phoenix、Opik、MLflow、OpenTelemetry、TruLens。
- Safety: NeMo Guardrails、Guardrails AI、Presidio、Llama Guard、prompt injection scanners、sandbox runtimes。

### Trend-aware survey procedure

1. GitHub Trendingのdaily、weekly、monthlyとPythonフィルタを定期取得する。
2. AI agent、coding agent、LLM、MCP、RAG、evaluation、inference、optimization、observability、memory、securityのトピックで関連候補を追加する。
3. 重複を正規化し、リポジトリの役割と依存関係をグラフ化する。
4. star増加だけでなく、commit、release、issue対応、contributors、license、SBOM、依存脆弱性を確認する。
5. 候補を「採用候補」「研究候補」「観測継続」「除外」に分ける。
6. 採用候補は固定評価で比較し、トレンド順位だけで自動導入しない。

### Trend-related risks

Trendingには、スキル、MCPサーバー、インストールスクリプト、ブラウザ操作、APIキーを扱うプロジェクトが混在する。最近のAIスキル周辺では、偽の修正や悪意あるスキルを配布して実行を誘導する事例が報告されているため、候補は必ず隔離環境、署名・ハッシュ確認、依存スキャン、権限最小化を通す。

## 9. 使用候補スタック

### 推奨する初期構成

| 層 | 主に使用する候補 | 担当 |
|---|---|---|
| 最適化制御 | 自作Control Plane + Optuna（提案） | 候補生成、試行管理、制約付きコスト最小化 |
| 分散探索 | Ray Tune | 評価試行の並列化、ASHA、早期停止 |
| ハーネス | LangGraphまたは既存の自作ハーネス | Supervisor、Worker、計画、再試行、停止、ツール実行 |
| コーディングエージェント | OpenHands、SWE-agent、OpenCode、Aider | 実際の開発タスクを実行する比較対象 |
| モデル抽象化 | LiteLLM | ローカルLLMと外部APIの統一呼び出し |
| モデルルーティング | RouteLLM、Semantic Router | タスク分類と品質・価格に基づくモデル選択 |
| ローカル推論 | vLLM、llama.cpp | OpenAI互換推論、量子化、KVキャッシュ、TPS/TTFT測定 |
| 思考予算 | DART、TokenTriage | 難易度に応じた低・中・高推論の切替 |
| プロンプト最適化 | GEPA、DSPy、agent-opt | プロンプト、few-shot、構成候補の探索 |
| RAG | LlamaIndexまたはHaystack + Qdrant | ingestion、検索、rerank、コンテキスト構成 |
| RAG評価 | Ragas、FlashRAG、BERGEN | retrievalと生成を含む全体評価 |
| コンテキスト・メモリ | Compact Memory、Mem0、Letta | 履歴圧縮、長期メモリ、関連情報選択 |
| コーディング評価 | Inspect AI、Coder Eval、SWE-bench、Terminal-Bench | sandbox内のテスト、タスク成功、A/B比較 |
| 再帰的ハーネス最適化 | [Google Research Harness²](https://github.com/google-research/harness2) | プロンプト、ツール、メモリ、スキル、サブエージェント、スクリプト、プラグインを提案・試行・合成 |
| 汎用評価 | DeepEval、promptfoo | 回帰テスト、LLM評価、CIゲート |
| 観測 | LangfuseまたはPhoenix | trace、token、cost、latency、tool call、失敗原因 |
| 実験・登録 | MLflowまたはOpik | dataset、候補、評価結果、プロンプト・設定の版管理 |
| ガードレール | NeMo Guardrails、Guardrails AI、Presidio | 入力、出力、PII、ツール引数、実行ポリシー |
| 隔離実行 | Docker、Firecracker、gVisor | コード実行、ブラウザ、外部通信の隔離 |
| 設定・秘密管理 | Hydra、Pydantic Settings、Vault/Infisical系 | 実験設定、環境差分、秘密情報の分離 |

### ハーネスの標準構成

```text
Task Intake
  ↓
Task Classifier
  ↓
Harness Policy
  ├─ planner / no-planner
  ├─ supervisor / worker
  ├─ model router
  ├─ reasoning budget
  ├─ tool and MCP allowlist
  ├─ context and memory policy
  ├─ retry and stop policy
  └─ verification policy
  ↓
Sandboxed Agent Runtime
  ├─ terminal
  ├─ filesystem
  ├─ git/worktree
  ├─ browser
  └─ MCP tools
  ↓
Verifier
  ├─ tests
  ├─ lint
  ├─ type check
  ├─ security scan
  └─ diff review
  ↓
Trace / Eval / Cost Store
  ↓
Optimizer and Registry
```

### 代替候補

- ハーネス: LangGraph、AutoGen、CrewAI、PydanticAI、Semantic Kernel、OpenHands、SWE-agent。
- 再帰的ハーネス: Google Research Harness²。Task-level recursionとHarnessing-level recursionを使い、Propose → Probe → Composeで候補ハーネスを改善する。
- モデルゲートウェイ: LiteLLM、Portkey Gateway、Langfuse AI Gateway。
- 推論: vLLM、SGLang、llama.cpp、TensorRT-LLM、Ollama、Xinference。
- 探索: Optuna、Ray Tune、Ax/BoTorch、Nevergrad。
- 評価: Inspect AI、DeepEval、promptfoo、Ragas、TruLens、OpenAI Evals。
- 監視: Langfuse、Phoenix、Opik、MLflow、OpenTelemetry。
- 安全: NeMo Guardrails、Guardrails AI、Presidio、Llama Guard、独自allowlist。

### 最小構成と拡張構成

| 段階 | 使用構成 | 目的 |
|---|---|---|
| 最小 | LiteLLM + LangGraph + pytest + Optuna + Langfuse | モデル、推論予算、再試行を最適化 |
| 開発評価 | OpenHands/SWE-agent + Inspect AI/Coder Eval + Docker | 実開発タスクを再現可能に評価 |
| プロンプト改善 | GEPA/DSPy + DeepEval/promptfoo + MLflow | トレースからプロンプト候補を生成・登録 |
| 分散探索 | Ray Tune + vLLM + Phoenix/MLflow | 多数の候補を並列評価 |
| RAG拡張 | LlamaIndex/Haystack + Qdrant + Ragas/FlashRAG | 検索・コンテキスト・回答を一体最適化 |
| 安全な自動適用 | Guardrails + sandbox + registry + rollback | 検証済み候補だけを自動有効化 |
