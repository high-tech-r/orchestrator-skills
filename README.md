# AI Orchestrator — 一人SIerフレームワーク

> **試用版 [v0.1.0](https://github.com/high-tech-r/orchestrator-skills/releases/tag/v0.1.0) を公開しています。** 隔離した環境の AI に作業を任せる拡張機能「[Software Factory](#software-factory試用版任意)」も試せます。

**Claude Code だけで「設計 → 実装 → テスト → チェック」の開発パイプラインを回す、AIオーケストレーションのフレームワークです。**

要件を自然言語で渡すと、Claude Code が `CLAUDE.md` と複数の Skill を順番に実行し、設計書・ソースコード・テスト・整合性レポートまでを一貫して生成します。「一人で受託開発の全工程を回す（一人SIer）」をAIで実現するための土台です。

### 全部を使いこなす必要はありません（まず入れるだけでも効きます）

機能はいろいろあります（品質ゲート・敵対的監査・誠実性チェック・セキュリティCI…）。一見すると盛りだくさんに見えるかもしれませんが、**README を全部理解して全機能を使いこなす必要はありません。** 段階的に導入できるよう設計しています。

- **まずは入れるだけ。** 必要なファイル（[オーケストレーション本体](#a-オーケストレーション本体必須)）を自分のプロジェクトに置くだけで、Claude Code が設計⇔コード⇔テストの突合や、**偽成功・エラーの握り潰し・IDOR といったありがちなバグ・問題をある程度自動で洗い出す**ようになります。
- **慣れてきたら足していく。** Claude Code と相談しながら、Gate 3（マージ前レビュー）・敵対的監査・依存の実在性チェック・定期監査…と、**必要な機能を少しずつ有効化**していけます（どれも opt-in か助言的で、いきなり全部を強制しません）。
- その積み重ねで、**受託会社のような品質・セキュリティの証跡**（設計書・テスト・品質/セキュリティレポート）が自然に残るよう設計しています。

迷ったら、まず [クイックスタート](#クイックスタート) の通りに動かして、出てきた成果物を眺めるところから始めてください。

### 特徴

- **ハイブリッド開発プロセス** — 全体はアジャイル（バックログ駆動・機能単位のイテレーション）、1機能の中はウォーターフォール（品質ゲート付きの工程直列）。[詳細](#開発の進め方--アジャイル--ウォーターフォールのハイブリッド)
- **API従量課金なし** — Claude Code（Pro/Maxプラン）の範囲内で完結（任意の定期auditのCI自動化だけは API キー利用＝従量課金）
- **品質ゲート内蔵** — Gate 1（設計レビュー）/ Gate 2（設計⇔コード⇔テスト突合）で自動差し戻し
- **セッション再開** — 中断しても `project_status.yaml` から続きを再開
- **バックログは HTML 1ファイル** — `docs/backlog.html` をブラウザで開くだけで、未完了/完了・優先度・Tier・種別の絞り込み・検索・進捗が使える（UX はテンプレートで担保。更新は `scripts/backlog.py`）
- **auto mode 前提の自走と停止点** — Claude Code の auto mode を正とし、Tier（S/A/B/C/D）が「人が立ち止まる地点」を決める（S: 設計承認＋マージ前／A: マージ前／B 以下: 後追いレビュー・滞留上限つき）
- **ステークホルダー向け説明資料も自動生成** — 品質レポート・セキュリティ証跡・設計サマリー・プレゼン用スライド（[Gamma](https://gamma.app) 取り込み → PPT/PDF 化対応）を納品・報告・合意形成のときに一括生成（[詳細](#納品ドキュメントステークホルダーへの説明gamma対応)）
- **レベル2セキュリティ同梱（無料ツールのみ）** — シークレット/SCA/SAST/ライセンス/DASTをCIの品質ゲートとして接続（[詳細](#セキュリティレベル2--無料ツールのみ)）
- **AI に作業を任せる拡張機能（試用版・任意）** — 承認した作業を、隔離した Docker コンテナの Codex や Claude Code に任せ、差分だけを受け取る（[詳細](#software-factory試用版任意)）

### 誰のためか

- AIオーケストレーションで一人SIer型の開発フローを試したい人
- 自分のプロジェクトに「設計→実装→テスト」の型と、AI生成コード向けのセキュリティを導入したい人

MITライセンスで公開しています。フォーク・改変・再配布は自由です（[LICENSE](LICENSE)）。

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

Gate 2 の後、`review-guide` が機能の Tier（リスク）を自動判定し、**Gate 3 として `/code-review`（マージ前の敵対的差分レビュー）を Tier に応じた深さで提案**します。これは強制ではなく助言で、実行するかは人間が決めます（Tier S/A は既定で提案、B 以下は差分の危険度に応じて提案）。加えて、実装中は誠実性フック（`.claude/hooks/honesty_check.py`）が「偽成功・握り潰し」等をコードを書いた瞬間に機械検出します。詳細は[オンデマンド／自動レイヤー](#オンデマンドスキルと自動レイヤー)。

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
| 誠実性フック（`.claude/hooks/honesty_check.py`） | 偽成功・無音握り潰し・`Bearer null` 等をコードを書いた瞬間に機械検出（非致命） | Edit/Write 時に自動（`.claude/settings.json` の hooks で発火） |
| Gate 3（`/code-review`） | Tier連動の敵対的差分レビューを提案 | review-guide 後・マージ前（人間が実行可否を判断） |
| Context7 MCP 照合 | 依存追加前にパッケージの実在性・最新APIを裏取り（slopsquatting対策） | `implement` で依存を足すとき（Context7 が使えないときは従来ルールにフォールバック） |
| 専門サブエージェント（`.claude/agents/`） | `honesty-auditor` / `authz-idor-auditor` / `contract-checker` が監査の高価値レンズを担当 | `audit`・レビューの検証時 |
| 定期 audit（`templates/scheduled-audit.yml`） | cron で audit を自動実行し結果を PR で起票（**opt-in・self-hosted・実行ごとに API 課金**） | 自分の repo にコピーして有効化した場合のみ（既定 四半期） |

## クイックスタート

clone から最初の成果物が出るまでを、この順番どおりに進めれば動きます。

> **導入は2通りあります。**
> - **① このリポジトリを clone / フォークして単体で動かす** → 以下の手順（1〜3）。
> - **② 既存プロジェクトに後付けする**（必要なファイルだけダウンロードして自分の PJ に入れる）→ [既存プロジェクトに組み込む](#既存プロジェクトに組み込む) を参照。コピーするファイルを目的別にまとめてあります。
>
> どちらの場合も、下の「2. リポジトリ設定の手動ステップ」は**自分の GitHub リポジトリで同じように**使えます。

### 1. clone してフックを入れる

```bash
git clone https://github.com/high-tech-r/orchestrator-skills.git
cd orchestrator-skills
pip install pre-commit && pre-commit install   # コミット前のシークレット検出
```

### 2. リポジトリ設定の手動ステップ（セキュリティ層を使う場合・無料ツールのみ）

GitHub の画面でしか有効化できない設定です。**自分の GitHub リポジトリ**（このリポジトリのフォークでも、ファイルを導入した既存プロジェクトでも同じ）で、セキュリティ層（レベル2）を使うときに **最初に1回だけ** 実施します。

1. Settings → Code security → **Dependabot alerts / security updates** を Enable
2. Settings → Code security → **Secret scanning（push protection）** を Enable
3. https://socket.dev から **Socket GitHub App** をインストール（slopsquatting対策・OSS無料）
4. Settings → Branches → main の保護で **`Security (Level 2)` を Required** に設定
5. https://semgrep.dev/explore で **AI Security / Shadow AI パック**の最新名を確認し、`.github/workflows/security.yml` のコメント箇所を有効化

> まず動かして試すだけなら 2 はスキップ可。後から有効化しても問題ありません。
> 各ステップの背景は [`docs/security/LEVEL2_SECURITY.md`](docs/security/LEVEL2_SECURITY.md) を参照。

### 3. Claude Code を起動して最初の要件を投入する

```bash
claude
```

起動したら、**作りたいものを自分の言葉で伝えるだけ**。技術スタックの提案・機能の洗い出し（F-001…）・抜け漏れの確認は、Claude Code が**対話で一緒に**進めます（要件定義フェーズ）。ガチガチに整理してから書く必要はありません。

```
社内で使う備品予約ツールを作りたいです。
- 社員が備品（プロジェクター・会議室など）を予約できる
- 誰がいつ何を借りているか一覧で見たい
- 同じ時間帯の二重予約は防ぎたい
利用者は社員10人ほど。要件の整理と、技術スタックの提案からお願いします。
```

すると Claude Code が対話で要件を構造化し（機能を F-001, F-002… に分解、受入条件・未決事項も整理）、技術スタックを理由つきで提案します。**あなたが「承認」するまで設計には進みません。** 承認後は 設計 →[Gate 1]→ 実装＋テスト →[Gate 2]→ レビューガイド の順にパイプラインが回り、`docs/` `src/` `tests/` に成果物を生成します。中断しても次回 `前回の続きからお願いします` で再開できます。

> **言語・フレームワークは任意**です（Python / Node.js / Go / Java など）。最初から決め打ちで指定しても、Claude Code に提案させても構いません。同梱のセキュリティCIも言語非依存で、**利用者が言語別の設定をする必要はありません**（ツールが言語・lockfile を自動判定し、`dependabot.yml` 等の言語別調整も `orchestrate` が初期化時に自動で行う）（[詳細](docs/security/LEVEL2_SECURITY.md#言語非依存について重要)）。

> **最初に「どう一緒に進めるか」を1回だけ合意します（作業合意インタビュー）。** 初期化時に Claude Code が次を確認し、`.orchestrator/working-agreement.md` に記録します（以降は引き継ぎ、変えたいときだけ再合意）:
> - **確認の粒度（権限ポスチャ）**: auto（既定・Claude Code の auto mode に任せる）／conservative（全部人が承認）／balanced／permissive
> - **git の役割**: コミットまで／ブランチ push＋PR 作成まで（既定）／マージまで
> - **ブランチ戦略**: 機能別（既定・`feat/F-XXX-…`）／まとめ／単一／main直（非推奨）
> - **その他**: コミット言語・レビュー深度・触ってほしくない領域 など自由に
>
> 「おまかせ」なら既定で進めます。詳細は `CLAUDE.md`（Rule 8/9）と [`docs/security/PERMISSION_POSTURE.md`](docs/security/PERMISSION_POSTURE.md)。

## 既存プロジェクトに組み込む

新規プロジェクトだけでなく、**すでにあるリポジトリにも後付けできる**。必要なファイルを目的別にコピーする。

### A. オーケストレーション本体（必須）

これが無いとパイプラインは動かない。フォルダごとコピーする。

```
CLAUDE.md            # ★既存に CLAUDE.md があるなら「上書きせずマージ」
.claude/skills/      # 全スキル + 共通ルール（_shared）+ Tier定義。フォルダごと
.claude/hooks/       # 誠実性チェック + 権限ポスチャのフック一式。フォルダごと。★settings.json の hooks で発火させる
.claude/agents/      # 監査用の専門サブエージェント（honesty-auditor / authz-idor-auditor / contract-checker）。フォルダごと
scripts/analyze_l1.py # 観測レシート → allow-list 候補の抽出（任意・単発実行）
scripts/backlog.py    # プロダクトバックログ（docs/backlog.html）の生成・更新 CLI。★必須
templates/backlog/    # バックログの HTML テンプレート（UX をフレームワークが担保）。★必須
```

> `.claude/hooks/honesty_check.py` は最優先原則「嘘をつくコードの禁止」の機械的バックストップ。
> Edit/Write 直後に無音 catch・握り潰し・`Bearer null` 等を検出する。有効化するには
> `.claude/settings.json` の `hooks` ブロック（下記 B でコピー）も併せて入れること。
>
> `.claude/hooks/` にはもう一つ、**権限ポスチャ**（どこまで AI に自動承認を委ねるか）の仕組みが入る
> （`policy.py` / `deny_guard.py` / `permission_gate.py` / `l1_shadow_log.py`）。Claude Code の auto mode を正とし、
> フックは「分類器が何と言おうと拒否する deny フロア」と観測レシートだけを足す（既定ポスチャ `auto`）。
> 企業向けには `conservative`（リポジトリ単位で Manual を強制）も選べ、どのポスチャでも**入れるだけで素の
> Claude Code より安全**になる。4ポスチャ（auto / conservative / balanced / permissive）の選び方は
> [`docs/security/PERMISSION_POSTURE.md`](docs/security/PERMISSION_POSTURE.md)。こちらも settings.json の
> `hooks`（下記 B）で発火させる。
>
> **既存プロジェクトへの導入は `scripts/apply_posture.py` で自動化できる**（このリポジトリの checkout から
> `python3 scripts/apply_posture.py [--posture auto|conservative] /path/to/your-project`）。フック配置・settings.json のマージ
> （**既存の allow・独自フックは温存**）・posture 初期値（既定 `auto`）の作成・レシートの .gitignore 追記までを冪等に行う。
> `--set-user-default-mode auto` を付けると `~/.claude/settings.json` の `permissions.defaultMode` も更新する（opt-in）。
> コミットはしないので、実行後に diff を確認してからコミットする。
>
> **バックログは HTML のみ**（`docs/backlog.html`）。既存の `docs/backlog.md` があれば
> `python3 scripts/backlog.py import-md docs/backlog.md --project "案件名"` で一度だけ移行し、旧 Markdown は削除する。

### B. レベル2セキュリティ一式（任意・推奨）

セキュリティも入れるなら追加でコピーする。

```
.pre-commit-config.yaml  .gitleaks.toml          # シークレット（コミット前）
.github/workflows/security.yml  dast-zap.yml     # CI品質ゲート / DAST
.github/PULL_REQUEST_TEMPLATE.md                 # AI利用チェック
.zap/rules.tsv                                   # ZAP抑制ルール
.claude/settings.json                            # 機密ファイルの読み取り禁止 + 誠実性フックの発火設定
docs/security/LEVEL2_SECURITY.md                 # 手順書
```

> **Dependabot を使う場合**: `templates/dependabot.yml`（言語・docker 用）を **自分の
> リポジトリの `.github/dependabot.yml` にコピー**してください。テンプレートを
> `templates/` に置いているのは、その言語・docker 更新をこのリポジトリ自体で走らせない
> ためです（このフレームワーク repo は github-actions 限定の `.github/dependabot.yml`
> を別途持ち、ワークフローの SHA ピン留めだけを追従更新します）。
> `labels:` で指定するラベルは事前に Issues → Labels で作成するか、不要なら削除します。

### C. 定期 audit の自動化（任意・opt-in）

audit（敵対的監査）を cron で自動実行したい場合のみ、`templates/scheduled-audit.yml` を
**自分のリポジトリの `.github/workflows/scheduled-audit.yml` にコピー**する。

```
templates/scheduled-audit.yml  →  .github/workflows/scheduled-audit.yml
```

- リポジトリ Secrets に **`ANTHROPIC_API_KEY`** を登録する（`Settings → Secrets and variables → Actions`）。
- 既定は**四半期ごと**。頻度は cron で調整（週次・月次にするほど**実行ごとに API 課金**が増える）。
- 中央監視ではなく、**あなたの repo・あなたの API キーで回る self-hosted 型**。作者は何も見ない。
- audit は**修正しない**。結果を `docs/audit/` とバックログに書いた PR を出すだけ（起票 → あなたが優先度判断）。
- 手動トリガー（Actions タブの workflow_dispatch）でも回せる。**入れなくても手動で `audit` スキルを呼べば十分**。

### 上書きせず「マージ」するファイル

既存プロジェクトに同名ファイルがある場合、潰さず中身を合流させる。

| ファイル | 対応 |
|---|---|
| `CLAUDE.md` | 既存の規約に本フレームワークのセクションを追記 |
| `.gitignore` | 既存ルールにシークレット/言語別の項目を追加 |
| `.claude/settings.json` | 既存の `permissions` があれば `deny`/`ask` 配列を結合。`hooks.PreToolUse` に権限ポスチャの3フック（deny_guard → permission_gate → l1_shadow_log）、`hooks.PostToolUse` に l1_shadow_log と誠実性フックを追加（既存フックがあれば配列に追記） |

### コピー不要

`README.md` / `LICENSE` / `example_requirements.yaml` はこのリポジトリ固有の説明物なので不要。

### 組み込み後

`claude` を起動して `前回の続きから` ではなく新しい要件を投入すれば、既存コードを文脈に含めてパイプラインが回る。**言語別のセキュリティ設定（dependabot 等）は `orchestrate` スキルが初期化時に自動で有効化する**ため、利用者がYAMLを手で触る必要はない（手動でやる場合は [`docs/security/LEVEL2_SECURITY.md`](docs/security/LEVEL2_SECURITY.md) 参照）。

> ⚠️ **既存PJはセキュリティゲートを即 block にしない**。過去の負債（古いCVE・既存指摘）で
> 無関係なPRまで赤になる。**`SECURITY_GATE_MODE=report`（助言モード）で導入 → 既存指摘を棚卸し
> → `block` → ブランチ保護で Required** の順で段階導入する（[手順](docs/security/LEVEL2_SECURITY.md#既存プロジェクトへの段階導入重要)）。
> 新規PJは最初から block（既定）でよい。秘密情報スキャンは常に block。

---

以下は各トピックの詳細です。

## Software Factory（試用版・任意）

承認した作業を、**隔離した Docker コンテナの中の Codex や Claude Code に任せ、差分を受け取る**拡張機能です。使わなければ、本体の動きは何も変わりません。

1. 人が、任せる作業と、変えてよいファイルを決めて承認する
2. AI がコンテナの中で作業する。つながる先は、許可した相手だけ
3. 決めたファイルの変更だけが、作業ごとのブランチに届く
4. 人（または Claude Code）が差分を読み、テストを流し、合流するか決める

**テストの合格やマージは自動で決めません。** `submitted` は「提出された」の意味で、合格ではありません。

| 項目 | 内容 |
|---|---|
| 必要なもの | WSL2 または Linux、Docker、Python 3.10 以上、ChatGPT または Claude の定額プラン（API キーは使わない） |
| 動作を確かめた環境 | WSL2（Ubuntu）のみ。別の PC や WSL2 以外の Linux は未確認。macOS は対象外 |
| Codex | 練習と、実際のプロジェクトの作業で成功 |
| Claude Code | 練習で成功。**フックのあるプロジェクト（本フレームワークを丸ごと導入したものを含む）では起動しない** |
| 夜間運転 | お試し。短い自動開始1回と、練習課題での約2時間48分の連続運転を確認。利用枠を使い切ったとき、複数の夜の継続は未確認 |
| 素材、リリース、配備、インフラ、監視のモジュール | 実際の外部サービスでは未確認 |

- **はじめ方**: [docs/factory/getting-started.md](docs/factory/getting-started.md) — 導入から練習、片付けまでを1本の手順で試せます
- 全体の説明: [docs/factory/README.md](docs/factory/README.md) ／ 試験の記録: [docs/factory/live-verification.md](docs/factory/live-verification.md)

うまく動かなかったときは、[Issue](https://github.com/high-tech-r/orchestrator-skills/issues) で教えてください。ログインの情報や、プロジェクトの中身は書かないでください。

## セッション再開

中断しても、次回 Claude Code 起動時に:

```
前回の続きからお願いします
```

と入力すれば、`.orchestrator/project_status.yaml` を読んで前回の続き（処理中だった機能・工程）から再開する。

## ディレクトリ構成

```
orchestrator-skills/
├── CLAUDE.md                        # オーケストレーターのメインルール
├── .claude/
│   ├── settings.json                # 権限制御（permissions.deny/ask）＋ フック発火設定（PreToolUse/PostToolUse）
│   ├── hooks/
│   │   ├── honesty_check.py         # 誠実性チェック（偽成功・握り潰しを書いた瞬間に検出）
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
│   └── factory_*.py                 # Software Factory（試用版・任意）
├── docker/factory/                  # Software Factory のワーカー用イメージ
├── web/factory/                     # Software Factory の確認画面（任意）
├── tests/                           # Software Factory の自動テスト
├── .pre-commit-config.yaml          # Gitleaks等のコミット前フック
├── .gitleaks.toml                   # シークレットスキャンのルール
├── .zap/rules.tsv                   # ZAP誤検知の抑制ルール
├── .gitignore
├── docs/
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

詳細は [`templates/stack-profiles/README.md`](templates/stack-profiles/README.md) を参照。

## セキュリティ（レベル2 / 無料ツールのみ）

AI駆動開発向けのレベル2セキュリティを無料ツールだけで組み込み済み。**言語非依存**で動作する。
詳細とセットアップ手順は [`docs/security/LEVEL2_SECURITY.md`](docs/security/LEVEL2_SECURITY.md) を参照。

> 本 README で「無料」とあるのは、各ツール・GitHub 機能を**フレームワーク作成時点の無料枠で選定**しているという意味です。各サービスの料金・無料枠は改定され得るため、導入時に各公式で確認してください。

- pre-commit（Gitleaks）でコミット前にシークレットをブロック
- GitHub Actions（`Security (Level 2)`）でPR時に TruffleHog / Semgrep / Trivy / OSV-Scanner を自動実行し、品質ゲートでマージを制御（いずれも言語自動判定。`pip-audit`(Python) / `composer-audit`(PHP) は対象ファイルが無ければ自動スキップ）
- Dependabot・Secret scanning・Socket(OSS無料App) はリポジトリ設定で有効化（手動）
- DAST（OWASP ZAP）は手動実行ワークフロー
- `.claude/settings.json` の `permissions.deny` で機密ファイルをAIから遮断
- **権限ポスチャ**（どこまで AI に自動承認を委ねるか）をユーザーが選べる。詳細は下記＋[`docs/security/PERMISSION_POSTURE.md`](docs/security/PERMISSION_POSTURE.md)
- **ステークホルダー説明用の証跡**: CIが SBOM（CycloneDX）・ライセンスレポート・SARIF を成果物として出力（private でも無料で証跡が残る）。ステークホルダー向けの説明は [`SECURITY.md`](SECURITY.md)、リリースごとのレポートは `security-report` スキルで生成

### 権限ポスチャ（自動承認をユーザーが選ぶ）— Claude Code の auto mode を正とする

Claude Code には **auto mode**（バックグラウンドの分類器が操作ごとに承認/拒否を判断するモード）があり、
ターミナル起動の組み込み既定にもなっている。本フレームワークはこれを**正**として扱い、フックは分類器と
競合する自動承認を足さない。足すのは「分類器が何と言おうと拒否する **deny フロア**」と観測レシートだけ。
**ユーザーがポスチャを選び、指示が無ければ前回の選択を引き継ぐ**（CLAUDE.md Rule 9。Git 役割分担の Rule 8 と同じ型）。

| posture | 誰が自動承認するか | 向いている人 |
|---|---|---|
| **auto**（推奨・既定） | Claude Code の auto mode 分類器（フックは allow を出さない） | 一人SIer・通常運用 |
| **conservative** | なし。リポジトリの settings.json に Manual（`defaultMode: "default"`）を書いて全員に強制 | 情報漏洩を防ぎたい企業・慎重派 |
| **balanced** | フック: 可逆・ローカル・読取専用のみ | auto mode が使えない環境 |
| **permissive** | フック: deny フロア以外すべて | auto mode が使えない環境でリスク受容 |

- **deny フロアは全ポスチャ・全モードで常時有効**: `rm -rf` / force push / sudo / `.env`・特権ファイル書込 / `curl|sh` 等の
  不可逆・外向き・自己権限昇格は auto mode でも permissive でも拒否する（だから全許可も責任もって選べる）。
  `permissions.ask`（`git push` 等）は auto mode でも必ず人に聞く。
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

### 使い始めるときの手動ステップ

ファイルを置くだけでは完結しない設定がある。自分の GitHub リポジトリ（フォークでも既存プロジェクトでも同じ）で
**最初に1回だけ**実施する。具体的な手順は上の[クイックスタート](#クイックスタート)の
「1. clone してフックを入れる」「2. リポジトリ設定の手動ステップ」と同じ（重複を避けここでは繰り返さない）。

各ステップの背景と詳細は [`docs/security/LEVEL2_SECURITY.md`](docs/security/LEVEL2_SECURITY.md) を参照。

## 納品ドキュメント（ステークホルダーへの説明・Gamma対応）

一人SIerがステークホルダー（顧客・発注元・パートナー等）に「何を作り、どう品質・セキュリティを担保したか」を説明するための成果物を、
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

## ライセンス

[MIT License](LICENSE) で公開しています。商用・非商用を問わず、フォーク・改変・再配布は自由です。
