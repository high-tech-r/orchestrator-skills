# 導入の手順

[README](../README.md) の「クイックスタート」の続きです。自分のプロジェクトへの組み込み方と、GitHub の設定をまとめています。

- [既存プロジェクトに組み込む](#既存プロジェクトに組み込む)
- [セキュリティ層の設定](#セキュリティ層の設定)
- [最初に決めること](#最初に決めること)
- [言語とフレームワーク](#言語とフレームワーク)

## 既存プロジェクトに組み込む

新規プロジェクトだけでなく、**すでにあるリポジトリにも後付けできる**。必要なファイルを目的別にコピーする。

### A. オーケストレーション本体（必須）

これが無いとパイプラインは動かない。フォルダごとコピーする。

```
CLAUDE.md            # ★既存に CLAUDE.md があるなら「上書きせずマージ」
.claude/skills/      # 全スキル + 共通ルール（_shared）+ Tier定義。フォルダごと
.claude/hooks/       # 誠実性チェック + 権限ポスチャのフック一式。フォルダごと。★settings.json の hooks で発火させる
.claude/agents/      # 監査用の専門サブエージェント（honesty-auditor / authz-idor-auditor / contract-checker）。フォルダごと
.claude/settings.json # 機密ファイルの読み取り禁止 + フックの発火設定。★必須。既存があるなら「上書きせずマージ」
scripts/analyze_l1.py # 観測レシート → allow-list 候補の抽出（任意・単発実行）
scripts/factory_setup.py scripts/factory_modules.py # 最初の聞き取りと、モジュールの選択。★必須
scripts/backlog.py    # プロダクトバックログ（docs/backlog.html）の生成・更新 CLI。★必須
templates/backlog/    # バックログの HTML テンプレート（UX をフレームワークが担保）。★必須
```

> `.claude/hooks/honesty_check.py` は最優先原則「嘘をつくコードの禁止」の機械的バックストップ。
> Edit/Write 直後に無音 catch・握り潰し・`Bearer null` 等を検出する。**`.claude/settings.json` の
> `hooks` が無いと、フックのファイルを置いても検査は動かない。** 検査が見るのは決まった書き方だけで、
> 意味の判断は Gate 2 で AI が行う。
>
> `.claude/hooks/` にはもう一つ、**権限ポスチャ**（どこまで AI に自動承認を委ねるか）の仕組みが入る
> （`policy.py` / `deny_guard.py` / `permission_gate.py` / `l1_shadow_log.py`）。Claude Code の auto mode を正とし、
> フックは「分類器が何と言おうと拒否する deny フロア」と観測レシートだけを足す（既定ポスチャ `auto`）。
> 企業向けには `conservative`（リポジトリ単位で Manual を強制）も選べ、どのポスチャでも deny フロアは
> 有効なまま。4ポスチャ（auto / conservative / balanced / permissive）の選び方は
> [`docs/security/PERMISSION_POSTURE.md`](security/PERMISSION_POSTURE.md)。こちらも `.claude/settings.json` の
> `hooks` で発火させる。deny フロアは決めておいた書き方との照合なので、危険な操作をすべて止める保証ではない。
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

既存プロジェクトに同名ファイルがある場合、潰さず中身を合流させる。**先にブランチを切っておくと、差分を見て戻せる。**

| ファイル | 対応 |
|---|---|
| `CLAUDE.md` | 既存の規約に本フレームワークのセクションを追記 |
| `.gitignore` | 既存ルールにシークレット/言語別の項目を追加 |
| `.claude/settings.json` | 既存の `permissions` があれば `deny`/`ask` 配列を結合。`hooks.PreToolUse` に権限ポスチャの3フック（deny_guard → permission_gate → l1_shadow_log）、`hooks.PostToolUse` に l1_shadow_log と誠実性フックを追加（既存フックがあれば配列に追記） |

### コピー不要

`README.md` / `LICENSE` / `example_requirements.yaml` はこのリポジトリ固有の説明物なので不要。

### 組み込み後

`claude` を起動して `前回の続きから` ではなく新しい要件を投入すれば、既存コードを文脈に含めてパイプラインが回る。**言語別のセキュリティ設定（dependabot 等）は `orchestrate` スキルが初期化時に自動で有効化する**ため、利用者がYAMLを手で触る必要はない（手動でやる場合は [`docs/security/LEVEL2_SECURITY.md`](security/LEVEL2_SECURITY.md) 参照）。

> ⚠️ **既存PJはセキュリティゲートを即 block にしない**。過去の負債（古いCVE・既存指摘）で
> 無関係なPRまで赤になる。**`SECURITY_GATE_MODE=report`（助言モード）で導入 → 既存指摘を棚卸し
> → `block` → ブランチ保護で Required** の順で段階導入する（[手順](security/LEVEL2_SECURITY.md#既存プロジェクトへの段階導入重要)）。
> 新規PJは最初から block（既定）でよい。秘密情報スキャンは常に block。

## セキュリティ層の設定

コミット前のシークレット検出は、各自の PC で次を1回実行すると有効になります。

```bash
pip install pre-commit && pre-commit install
```

### GitHub の画面で行う設定（無料ツールのみ）

GitHub の画面でしか有効化できない設定です。**自分の GitHub リポジトリ**（このリポジトリのフォークでも、ファイルを導入した既存プロジェクトでも同じ）で、セキュリティ層（レベル2）を使うときに **最初に1回だけ** 実施します。

1. Settings → Code security → **Dependabot alerts / security updates** を Enable
2. Settings → Code security → **Secret scanning（push protection）** を Enable
3. https://socket.dev から **Socket GitHub App** をインストール（slopsquatting対策・OSS無料）
4. Settings → Branches → main の保護で **`Security (Level 2)` を Required** に設定
5. https://semgrep.dev/explore で **AI Security / Shadow AI パック**の最新名を確認し、`.github/workflows/security.yml` のコメント箇所を有効化

> まず動かして試すだけなら、この節は飛ばせます。後から有効化しても問題ありません。
> 各ステップの背景は [`docs/security/LEVEL2_SECURITY.md`](security/LEVEL2_SECURITY.md) を参照。

## 最初に決めること

**最初に「どう一緒に進めるか」を1回だけ合意します（作業合意インタビュー）。** 初期化時に Claude Code が次を確認し、`.orchestrator/working-agreement.md` に記録します（以降は引き継ぎ、変えたいときだけ再合意）:

- **確認の粒度（権限ポスチャ）**: auto（既定・Claude Code の auto mode に任せる）／conservative（全部人が承認）／balanced／permissive
- **git の役割**: コミットまで／ブランチ push＋PR 作成まで（既定）／マージまで
- **ブランチ戦略**: 機能別（既定・`feat/F-XXX-…`）／まとめ／単一／main直（非推奨）
- **その他**: コミット言語・レビュー深度・触ってほしくない領域 など自由に

「おまかせ」なら既定で進めます。詳細は `CLAUDE.md`（Rule 8/9）と [`docs/security/PERMISSION_POSTURE.md`](security/PERMISSION_POSTURE.md)。

## 言語とフレームワーク

**言語・フレームワークは任意**です（Python / Node.js / Go / Java など）。最初から決め打ちで指定しても、Claude Code に提案させても構いません。同梱のセキュリティCIも言語非依存で、**利用者が言語別の設定をする必要はありません**（ツールが言語・lockfile を自動判定し、`dependabot.yml` 等の言語別調整も `orchestrate` が初期化時に自動で行う）（[詳細](security/LEVEL2_SECURITY.md#言語非依存について重要)）。
