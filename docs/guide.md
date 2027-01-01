# くわしい使い方

[README](../README.md) の続きです。導入の手順は [installation.md](installation.md)、Software Factory は [factory/getting-started.md](factory/getting-started.md) にあります。

- [最初の聞き取り](#最初の聞き取り)
- [開発の進め方](#開発の進め方--アジャイル--ウォーターフォールのハイブリッド)
- [オンデマンドスキルと自動レイヤー](#オンデマンドスキルと自動レイヤー)
- [セッション再開](#セッション再開)
- [スタックプロファイル](#スタックプロファイル言語fw非依存の仕組み)
- [セキュリティ](#セキュリティレベル2--無料ツールのみ)
- [納品ドキュメント](#納品ドキュメントステークホルダーへの説明gamma対応)
- [ディレクトリ構成](#ディレクトリ構成)
- [検証ポイント（保守者向け）](#検証ポイントフレームワーク自体の動作確認保守者向け)

## 最初の聞き取り

新しいプロジェクトでは、要件定義の前に AI が質問します（`setup-interview` スキル）。あとから始めたいときは「最初の聞き取りをお願いします」と伝えます。

| 回 | 聞くこと |
|---|---|
| 1 | 何をしたいか、何を作るか、今の段階、経験、絵・音・3Dモデルの要否 |
| 2 | 予算、契約中の AI のプラン、使うツール、素材を作るもの、パソコン、Docker、どこまで任せるか |
| 3 | 公開先、インフラ、監視、管理画面、期限 |

答えから `scripts/factory_setup.py` が次の2つを作ります。選び方は決まっているので、同じ答えなら同じ計画になります。

- `docs/setup-plan.md` — 使うモジュールと理由、**人が準備すること**、いつも人が行うこと、注意、まだ決まっていないこと
- `.orchestrator/setup.json` — 同じ内容の機械用の記録。次回からは聞き直さずに引き継ぐ

計画を作っても、導入、契約、ログイン、作業の開始は行われません。答えはリポジトリに残るので、パスワードや顧客の名前は書かないでください。

## 開発の進め方 — アジャイル × ウォーターフォールのハイブリッド

このフレームワークはどちらか一方ではなく、**2つを組み合わせたハイブリッド**です。

- **プロジェクト全体はアジャイル（イテレーティブ / インクリメンタル）**
  要件をバックログ（機能一覧 F-001, F-002, ...）に分解し、**1機能ずつ**「設計→実装→テスト→レビュー」を完結させてから次の機能へ進みます。動くものが機能単位で積み上がり、途中の要件追加・変更はバックログに積んで次のイテレーションで扱います。
- **1機能の内側はウォーターフォール（V字モデル）**
  各機能は「設計 → Gate 1 → 実装＋テスト設計 → Gate 2 → レビュー」を必ずこの順で通ります。設計書・コード・テストを品質ゲートで突合するドキュメント駆動なので、受託開発でステークホルダーに見せられる設計書と品質証跡が自然に残ります。納品・報告・合意形成のときには、これらを元にステークホルダー向けの説明資料一式（品質・セキュリティレポート＋プレゼン用スライド）を `delivery` スキルで自動生成できます（後述のオンデマンドスキル）。

つまり「全機能をまとめて設計してから一気に実装する」純ウォーターフォールでも、「設計書なしでコードから書き始める」プロトタイピングでもありません。**ドキュメントと証跡を残しながら、機能単位で速く回す**ための構成です。

### パイプラインの流れ（1機能ごとに繰り返す）

```mermaid
flowchart TD
    R["要件定義（対話）<br>skill: requirements"] -- ユーザー承認 --> B["バックログ化<br>機能一覧 F-001, F-002, ..."]
    B --> D["設計書生成<br>skill: design"]
    D --> G1{"Gate 1<br>設計レビュー"}
    G1 -- "FAIL（自動差し戻し）" --> D
    G1 -- PASS --> I["実装<br>skill: implement"]
    G1 -- PASS --> T["テスト仕様書<br>skill: test-design"]
    I --> TC["テストコード生成<br>skill: implement"]
    T --> TC
    TC --> G2{"Gate 2<br>設計⇔コード⇔テスト突合"}
    G2 -- "FAIL（自動差し戻し）" --> I
    G2 -- PASS --> RG["テスト手順書生成<br>skill: review-guide"]
    RG --> G3{"Gate 3: マージ前レビュー提案（任意）<br>/code-review（Tier連動・敵対的差分レビュー）"}
    G3 --> HR["人間レビュー（動作確認）"]
    HR -- 次の機能へ --> D
```

実装とテスト仕様書は**同じ設計書から並列に**作られ（テストファースト思想: テスト設計は実装コードを見ない）、Gate 2 で三者を突合します。Gate の差し戻しは自動で行われ、3回連続 FAIL したときだけ人間にエスカレーションされます。

Gate 2 の後、`review-guide` が機能の Tier（リスク）を自動判定し、**Gate 3 として `/code-review`（マージ前の敵対的差分レビュー）を Tier に応じた深さで提案**します。これは強制ではなく助言で、実行するかは人間が決めます（Tier S/A は既定で提案、B 以下は差分の危険度に応じて提案）。加えて、実装中は誠実性フック（`.claude/hooks/honesty_check.py`）がエラーの握り潰しなど、決まった書き方を書いた瞬間に機械検出します（意味の判断は Gate 2 で AI が行います）。詳細は[オンデマンド／自動レイヤー](#オンデマンドスキルと自動レイヤー)。

### 人間（あなた）がやることは実質3つ（＋必要に応じてステークホルダーへの資料共有）

| タイミング | やること |
|---|---|
| 最初 | 要件定義の対話に答え、要件定義書を**承認**する（承認まで先へ進まない）。必要なら顧客と要件を共有して合意する（確認用スライドも生成可） |
| 1機能が完成するたび | 生成されたテスト手順書（`docs/review_map/`）どおりに動作確認する |
| Gate が3回連続 FAIL したとき | エスカレーションを受けて判断する（設計・実装・差し戻しは普段 AI が自走） |
| （任意）納品・報告のタイミング | `delivery` 等で品質/セキュリティレポート・設計サマリー・スライドを生成し、ステークホルダーへ共有する（**生成は AI**。最終確認と共有先の判断が人間） |

上の3つが開発を回している間の作業。ステークホルダーへの資料共有は必要なときだけで（着手前の**要件合意**・納品時の**報告**の2点。どちらも Gamma でスライド化可）、なければ不要。

### 各工程と成果物の対応

| 工程 | Skill | 成果物 |
|---|---|---|
| 最初の聞き取り（初回だけ） | `setup-interview` | `docs/setup-plan.md` / `.orchestrator/setup.json` |
| 0. 要件定義（対話型） | `requirements` | `docs/requirements.md` / `docs/backlog.html`（HTML のみ。`scripts/backlog.py` で更新。任意で顧客確認用スライド `docs/requirements_presentation_*.md`） |
| 1. パイプライン制御・再開 | `orchestrate` | `.orchestrator/project_status.yaml` |
| 2. 設計 | `design` | `docs/design/F-XXX.md` |
| 3. **Gate 1**: 設計レビュー | `consistency-check` | `docs/consistency_report/F-XXX_gate1.md` |
| 4. 実装（5と並列） | `implement` | `src/` |
| 5. テスト仕様書（4と並列） | `test-design` | `docs/test_spec/F-XXX.md` |
| 6. テストコード生成 | `implement` | `tests/` |
| 7. **Gate 2**: 整合性チェック | `consistency-check` | `docs/consistency_report/F-XXX_gate2.md` |
| 8. テスト手順書 | `review-guide` | `docs/review_map/F-XXX.md` |
| 9. **Gate 3**: マージ前レビュー提案（任意） | `/code-review` | Tier連動の敵対的差分レビュー（提案。人間が実行可否を判断） |

### オンデマンドスキルと自動レイヤー

**オンデマンドスキル**（パイプライン外。必要なときに指示して単発実行）:

| Skill | 用途 | 実行タイミングの目安 |
|---|---|---|
| `audit` | 敵対的コードベース監査（機能単位ゲートの死角＝境界間・並行性・IDOR・偽成功バグを全域横断で反証探索）。高価値レンズは専門サブエージェント（`.claude/agents/`）を活用 | 機能3〜5件ごと / リリース前 / 定期 |
| `quality-report` | ステークホルダー向け品質レポート（テスト・バグ・ゲート通過状況） | 納品・報告時 |
| `security-report` | ステークホルダー向けセキュリティ証跡レポート | 納品・報告時 |
| `delivery` | ステークホルダー向けの説明資料一式を `docs/delivery/` に集約（上2つ＋設計サマリー＋[Gamma](https://gamma.app) 取り込み用スライド）。任意で共有Webページ（claude.ai Artifact）も生成可（[詳細](#納品ドキュメントステークホルダーへの説明gamma対応)） | 納品・報告・合意形成のとき |

**自動／任意レイヤー**（明示指示や条件で働く。すべて opt-in か助言的で、パイプラインをブロックしない）:

| レイヤー | 何をするか | いつ |
|---|---|---|
| 誠実性フック（`.claude/hooks/honesty_check.py`） | 無音握り潰し・`Bearer null` 等の決まった書き方を、書いた瞬間に機械検出（非致命） | Edit/Write 時に自動（`.claude/settings.json` の hooks で発火） |
| Gate 3（`/code-review`） | Tier連動の敵対的差分レビューを提案 | review-guide 後・マージ前（人間が実行可否を判断） |
| Context7 MCP 照合 | 依存追加前にパッケージの実在性・最新APIを裏取り（slopsquatting対策） | `implement` で依存を足すとき（Context7 が使えないときは従来ルールにフォールバック） |
| 専門サブエージェント（`.claude/agents/`） | `honesty-auditor` / `authz-idor-auditor` / `contract-checker` が監査の高価値レンズを担当 | `audit`・レビューの検証時 |
| 定期 audit（`templates/scheduled-audit.yml`） | cron で audit を自動実行し結果を PR で起票（**opt-in・self-hosted・実行ごとに API 課金**） | 自分の repo にコピーして有効化した場合のみ（既定 四半期） |

## セッション再開

中断しても、次回 Claude Code 起動時に:

```
前回の続きからお願いします
```

と入力すれば、`.orchestrator/project_status.yaml` を読んで前回の続き（処理中だった機能・工程）から再開する。

## スタックプロファイル（言語/FW非依存の仕組み）

「設計→実装→テスト→レビュー」の**観点はフレームワークが所有**し、**具体（起動・テスト・
外部作用の fake 等のコマンド/イディオム）はスタックプロファイルに分離**する。これにより
FastAPI 前提を脱し、`design` は HTTP 以外（ジョブ/イベント/CLI/スケジュール）も扱える。

- フレームワークが持つのは**契約**: `templates/stack-profiles/_template.md`
  （起動 / テスト / 種別ごとの確認 / テストダブル / 依存 / 落とし穴）
- 同梱の `laravel.md` / `fastapi.md` は**リファレンス例**（権威ではない・バージョンで腐る前提で「要確認」明記）
- 初期化時、`orchestrate` が適用先の**プロジェクト側 `.orchestrator/stack-profile.md`** を
  用意（一致する例があれば下敷きに、無ければ契約に沿って生成）。以後 `design` /
  `test-design` / `implement` / `review-guide` がこれを参照する

> 同梱例が古くても害は小さい（権威ではないため）。適用先の Claude Code が現行バージョンとの
> 食い違いに気づいたら、プロジェクト側のプロファイルを更新する ── という前提で設計している。

詳細は [`templates/stack-profiles/README.md`](../templates/stack-profiles/README.md) を参照。

## セキュリティ（レベル2 / 無料ツールのみ）

AI駆動開発向けのレベル2セキュリティを無料ツールだけで組み込み済み。**言語非依存**で動作する。
詳細とセットアップ手順は [`docs/security/LEVEL2_SECURITY.md`](security/LEVEL2_SECURITY.md) を参照。

> 本 README で「無料」とあるのは、各ツール・GitHub 機能を**フレームワーク作成時点の無料枠で選定**しているという意味です。各サービスの料金・無料枠は改定され得るため、導入時に各公式で確認してください。

- pre-commit（Gitleaks）でコミット前にシークレットをブロック
- GitHub Actions（`Security (Level 2)`）でPR時に TruffleHog / Semgrep / Trivy / OSV-Scanner を自動実行し、品質ゲートでマージを制御（いずれも言語自動判定。`pip-audit`(Python) / `composer-audit`(PHP) は対象ファイルが無ければ自動スキップ）
- Dependabot・Secret scanning・Socket(OSS無料App) はリポジトリ設定で有効化（手動）
- DAST（OWASP ZAP）は手動実行ワークフロー
- `.claude/settings.json` の `permissions.deny` で機密ファイルをAIから遮断
- **権限ポスチャ**（どこまで AI に自動承認を委ねるか）をユーザーが選べる。詳細は下記＋[`docs/security/PERMISSION_POSTURE.md`](security/PERMISSION_POSTURE.md)
- **ステークホルダー説明用の証跡**: CIが SBOM（CycloneDX）・ライセンスレポート・SARIF を成果物として出力（private でも無料で証跡が残る）。ステークホルダー向けの説明は [`SECURITY.md`](../SECURITY.md)、リリースごとのレポートは `security-report` スキルで生成

### 権限ポスチャ（自動承認をユーザーが選ぶ）— Claude Code の auto mode を正とする

Claude Code には **auto mode**（バックグラウンドの分類器が操作ごとに承認/拒否を判断するモード）があり、
ターミナル起動の組み込み既定にもなっている。本フレームワークはこれを**正**として扱い、フックは分類器と
競合する自動承認を足さない。足すのは「分類器が何と言おうと拒否する **deny フロア**」と観測レシートだけ。
**ユーザーがポスチャを選び、指示が無ければ前回の選択を引き継ぐ**（CLAUDE.md Rule 9。Git 役割分担の Rule 8 と同じ型）。

| posture | 誰が自動承認するか | 向いている人 |
|---|---|---|
| **auto**（推奨・既定） | Claude Code の auto mode 分類器（フックは allow を出さない） | 通常の開発 |
| **conservative** | なし。リポジトリの settings.json に Manual（`defaultMode: "default"`）を書いて全員に強制 | 情報漏洩を防ぎたい企業・慎重派 |
| **balanced** | フック: 可逆・ローカル・読取専用のみ | auto mode が使えない環境 |
| **permissive** | フック: deny フロア以外すべて | auto mode が使えない環境でリスク受容 |

- **deny フロアは全ポスチャ・全モードで常時有効**: `rm -rf` / force push / sudo / `.env`・特権ファイル書込 / `curl|sh` 等の
  不可逆・外向き・自己権限昇格は auto mode でも permissive でも拒否する（だから全許可も責任もって選べる）。
  `permissions.ask` の操作と、`main` やステージングなど守るブランチへの push は auto mode でも必ず人に聞く（作業ブランチへの push は聞かない）。
- **リポジトリは権限を「締める」ことはできるが「緩める」ことはできない**。Manual はプロジェクト設定から強制できる一方、
  **auto mode を既定にするのは人の設定**。`permissions.defaultMode: "auto"` は**プロジェクトの `.claude/settings.json`
  では無効**（Claude Code 仕様）。`~/.claude/settings.json` に書くか、`claude --permission-mode auto` で起動するか、
  `python3 scripts/apply_posture.py --set-user-default-mode auto .` を使う。ポスチャ `auto` なのにセッションが auto mode
  でないときは、フックが初回に**その旨を表示**する（「自動承認されているつもり」にさせない）。
- ポスチャは `.orchestrator/permission_posture.json` に永続化。壊れていれば安全側（conservative）に倒し**明示する**。
- （任意）分類器にフレームワークの意図を教える推奨ルール `templates/auto-mode-rules.json` を
  `python3 scripts/apply_posture.py --install-auto-mode-rules` で `~/.claude/settings.json` にマージできる（全プロジェクトに効く・`--remove-auto-mode-rules` で除去）。
- 全ポスチャで操作を観測レシートに記録（秘密は redact 済み・コミット禁止）。溜まったら
  `python3 scripts/analyze_l1.py` で「毎回 yes している可逆コマンド」を allow-list 候補として抽出できる（人が精査して採用）。

## 納品ドキュメント（ステークホルダーへの説明・Gamma対応）

ステークホルダー（顧客・発注元・パートナー等）に「何を作り、どう品質・セキュリティを担保したか」を説明するための成果物を、
**納品・中間報告・合意形成のとき**に `docs/delivery/` へ一括生成できる。パイプライン外の**オンデマンドスキル**として実行する。

```
納品ドキュメントを作成してください
```

`delivery` スキルが以下を生成する（`quality-report` / `security-report` を内包）:

| 成果物 | 内容 |
|---|---|
| `index.md` | 納品物一覧＋担保方法の要約 |
| `design_summary.md` | ステークホルダー向け設計サマリー（提供機能・構成） |
| `quality_report_*.md` | テスト件数・合否・カバレッジ・Gate通過・既知の不具合 |
| `security_report_*.md` | セキュリティ検査内容と証跡（SBOM・ライセンス等） |
| `presentation_*.md` | ステークホルダー説明用スライド（**Gamma取り込み用Markdown**） |

### Gamma でスライド/PPTにする

`presentation_*.md` は [Gamma](https://gamma.app) への取り込みを前提に、`---`（水平線）で
スライドを区切った形式で生成される。

1. Gamma で **Import → Markdown** を選び、`presentation_*.md` を貼り付け／アップロード
2. `---` ごとに自動でスライド分割される
3. テーマを選んで微調整し、**PPT / PDF にエクスポート**してステークホルダーに提示

> 数値・合否はレポートと一致させ、不利な事実も省かない（スライドも証跡同様、嘘をつかない）。

同じ Gamma 取り込みの手順は**要件定義の段階でも使えます**。`requirements` スキルが任意で生成する
顧客確認用スライド（`docs/requirements_presentation_*.md`）を Gamma に取り込めば、**着手前に顧客と
スコープを合意**できます（受託で最重要の「言った・言わない」防止）。この資料でも未決事項・スコープ外は
隠さず載せます。

## ディレクトリ構成

```
orchestrator-skills/
├── CLAUDE.md                        # オーケストレーターのメインルール
├── .claude/
│   ├── settings.json                # 権限制御（permissions.deny/ask）＋ フック発火設定（PreToolUse/PostToolUse）
│   ├── hooks/
│   │   ├── honesty_check.py         # 誠実性チェック（握り潰しなどの決まった書き方を、書いた瞬間に検出）
│   │   ├── policy.py                # 権限ポスチャの真実源: deny フロア regex ＋ 可逆性分類器
│   │   ├── deny_guard.py            # 独立フロア強制（不可逆/外向き/自己権限昇格を常時拒否）
│   │   ├── permission_gate.py       # ポスチャ駆動の自動承認ゲート（conservative/balanced/permissive）
│   │   └── l1_shadow_log.py         # 観測レシート記録（redact 済み・yes を押した実績を蓄積）
│   ├── agents/                      # 監査用の専門サブエージェント（audit が活用）
│   │   ├── honesty-auditor.md       # L2/L5: 偽成功・握り潰し・嘘のインターフェース
│   │   ├── authz-idor-auditor.md    # L1: 認可・マルチテナントIDOR
│   │   └── contract-checker.md      # L3/L4: 境界契約・並行性
│   └── skills/
│       ├── _shared/
│       │   └── test-quality-rules.md  # テスト品質ルールの共通真実源
│       ├── setup-interview/SKILL.md # 最初の聞き取り（使うモジュールと、人が準備すること）
│       ├── requirements/SKILL.md    # 要件定義（対話型）
│       ├── orchestrate/SKILL.md     # パイプライン制御・初期化
│       ├── design/SKILL.md          # 設計書生成
│       ├── implement/SKILL.md       # ソースコード生成
│       ├── test-design/SKILL.md     # テスト仕様書生成
│       ├── consistency-check/SKILL.md  # Gate 1 & Gate 2
│       ├── review-guide/
│       │   ├── SKILL.md             # レビュー手順書生成
│       │   └── review_tier_definition.yaml  # Tier自動判定の定義
│       ├── audit/
│       │   ├── SKILL.md             # 敵対的コードベース監査（オンデマンド）
│       │   └── lens-rubric.md       # 観点ラブリック L1〜L9（サブエージェントに全文貼付）
│       ├── security-report/SKILL.md # ステークホルダー向けセキュリティ証跡（オンデマンド）
│       ├── quality-report/SKILL.md  # ステークホルダー向け品質レポート（オンデマンド）
│       ├── delivery/SKILL.md        # 納品ドキュメント一式の集約（オンデマンド）
│       └── factory-*/ ほか          # Software Factory 用（試用版・任意）
├── .github/
│   ├── workflows/
│   │   ├── security.yml             # レベル2セキュリティCI（品質ゲート）
│   │   ├── dast-zap.yml             # DAST（OWASP ZAP・手動実行）
│   │   └── actionlint.yml           # ワークフロー定義の静的検証（再発防止）
│   ├── dependabot.yml               # github-actions を SHA ピン追従更新（この repo 自身用）
│   └── PULL_REQUEST_TEMPLATE.md     # AI利用チェック付きPRテンプレート
├── templates/
│   ├── dependabot.yml               # 依存更新の設定テンプレ（.github/ にコピーして使う）
│   ├── scheduled-audit.yml          # 定期 audit のワークフローテンプレ（opt-in・.github/workflows/ にコピー）
│   ├── backlog/backlog.html         # バックログの HTML テンプレート（絞り込み・検索・進捗・ダーク対応。UX をここで担保）
│   ├── auto-mode-rules.json         # auto mode 分類器の推奨ルール（opt-in。apply_posture.py --install-auto-mode-rules）
│   └── stack-profiles/              # スタック別の起動/テスト/fake手順
│       ├── _template.md             # プロファイルの契約（観点）
│       ├── laravel.md / fastapi.md  # リファレンス例（要確認・権威ではない）
│       └── README.md
├── scripts/
│   ├── analyze_l1.py                # 観測レシート → allow-list 昇格候補の抽出
│   ├── apply_posture.py             # 既存PJへの権限ポスチャ導入（温存マージ・冪等・--posture / --set-user-default-mode）
│   ├── backlog.py                   # プロダクトバックログ（docs/backlog.html）の生成・更新 CLI
│   ├── verify_permission_hooks.py   # フック一式の検証ハーネス（保守者向け・auto mode 共存を含む）
│   ├── factory_setup.py             # 最初の聞き取りの質問と、準備の計画の作成
│   └── factory_*.py                 # Software Factory（試用版・任意）
├── docker/factory/                  # Software Factory のワーカー用イメージ
├── web/factory/                     # Software Factory の確認画面（任意）
├── tests/                           # Software Factory の自動テスト
├── .pre-commit-config.yaml          # Gitleaks等のコミット前フック
├── .gitleaks.toml                   # シークレットスキャンのルール
├── .zap/rules.tsv                   # ZAP誤検知の抑制ルール
├── .gitignore
├── docs/
│   ├── installation.md              # 導入の手順
│   ├── guide.md                     # くわしい使い方（この文書）
│   ├── security/
│   │   ├── LEVEL2_SECURITY.md       # セキュリティ構成の解説・手順
│   │   └── PERMISSION_POSTURE.md    # 権限ポスチャ（auto mode を正とする4ポスチャ + 常時 deny フロア）
│   ├── factory/                     # Software Factory の説明（はじめ方は getting-started.md）
│   └── delivery/README.md           # 納品ドキュメントフォルダの規約
├── SECURITY.md                      # ステークホルダー向けセキュリティ説明書
├── example_requirements.yaml        # テスト用要件サンプル
└── README.md
```

## 実行後に生成される成果物

```
├── .orchestrator/
│   ├── project_status.yaml         # 状態管理（再開地点）
│   ├── setup.json                  # 最初の聞き取りの答えと、使うモジュール
│   ├── working-agreement.md        # 作業合意（git役割・ブランチ戦略・その他。初期化で合意し引き継ぐ）
│   └── permission_posture.json     # 選択した権限ポスチャ（引き継がれる。既定 auto）
├── docs/
│   ├── backlog.html           # プロダクトバックログ（HTML 1ファイル。ブラウザで開いて絞り込み・検索・進捗。scripts/backlog.py で更新）
│   ├── design/F-001.md        # 設計書
│   ├── test_spec/F-001.md     # テスト仕様書
│   ├── consistency_report/    # 整合性レポート
│   ├── review_map/F-001.md    # レビュー対象マップ
│   └── delivery/              # ステークホルダー向け納品ドキュメント（報告・納品時に生成）
├── src/                       # ソースコード
└── tests/                     # テストコード
```

## 検証ポイント（フレームワーク自体の動作確認・保守者向け）

> このフレームワーク自体が正しく動くかを確かめるための観点です（利用者の日常操作ではありません）。

1. Claude CodeがSkillを正しく認識して順番に実行するか
2. Gate判定で問題を検出して差し戻しが機能するか
3. project_status.yamlでセッション再開できるか
4. SKILL.mdのサイズがContext Rotを起こさないか
5. 成果物の品質（設計書・コード・テストの整合性）
6. セキュリティCI（`Security (Level 2)`）が生成物に対して品質ゲートとして機能するか
7. 権限ポスチャのフック一式（決定表・フォールバック・redact・導入スクリプト）:
   `python3 scripts/verify_permission_hooks.py` で自動検証できる（ライブセッション不要・全PASSで exit 0）
