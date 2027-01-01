# Software Factory

## 概要

人の承認や付き添いをできるだけ減らし、AI が自律的にソフトウェア（Web、スマホアプリ、ゲーム、受託案件など）を開発する仕組み。
人が関わるのは、最初の環境づくり、AI が文書にまとめた方向性や判断への回答、成果物の確認。承認が要ることは、なるべくまとめて一度に聞く。
本体は「設計→実装→テスト→チェック」のパイプラインで、必要に応じて試用版のモジュール（`docs/factory/`）を足す。
ユーザー（Kojiro）が要件を自然言語で指示し、各Skillを順番に実行して成果物を生成する。

## パイプラインフロー

```
最初の聞き取り（初回だけ）→ 要件定義（対話型）→ [承認] → 設計 → [Gate 1] → 実装＋テスト設計（並列） → テストコード生成 → [Gate 2] → レビューガイド → [Gate 3: code-review] → 人間レビュー
```

## 最優先原則: 実装の誠実性（嘘をつくコードの禁止）

**他のどのルールより優先する。** AIは「動いているように見える」コードを書きがちだが、
人間テスターが「成功した」と誤認する一方で実際には機能していない ── これが開発者にとって
最悪の事故（顧客の信頼喪失・回復不能なアカウント等）を生む。以下を全工程で厳守する。

1. **未実装機能を「成功」として返さない**
   - 実装していない機能は `501 Not Implemented` / `503` を返すか、UIに「未実装」を明示する
   - 「メール送信しました」「登録しました」等の成功メッセージは、**実際に処理が完了した場合のみ**表示する
   - 例: メールを送らずに `{"message": "送信しました"}` を返すのは禁止

2. **エラーを無音で握り潰さない**
   - `catch` で例外を飲み込むときは、最低でもログを出すか、呼び出し元に失敗を伝える（`false` / エラー状態を返す）
   - 特に**認証エラー（401）は必ずリカバリ処理**（ログアウト→ログイン画面へ）を行う。`null` を返して握り潰さない

3. **壊れた状態のデータを「正常」として作成しない**
   - DBに書き込む前に、そのデータで後続機能が動作するか確認する（例: `hashed_password` が NULL のユーザーを作らない）
   - 「作成成功（201）」は、**後から利用可能な状態**になっていることを意味する

4. **未実装フローには「準備中」を正直に表示する**
   - APIが未実装のままUIだけ作る場合、ユーザーに伝わるよう明示する（無効な値を送って失敗させない。例: `Authorization: Bearer null` を送らない）

この原則は次の3層で強制する:
1. `implement`（生成時の禁止事項・プロンプト）
2. `.claude/hooks/honesty_check.py`（**書いた瞬間の機械検査**。Edit/Write/MultiEdit の PostToolUse で
   無音 catch・握り潰し・`Bearer null` 等の構文的ホットスポットを検出し、Claude に修正/釈明を求める。
   非致命。`.claude/settings.json` の `hooks` で発火）
3. `consistency-check` Gate 2（設計⇔コード⇔テスト突合での嘘の検出）

## 実行ルール

### 1. 状態管理
- `.orchestrator/project_status.yaml` を常に最新に保つ
- 各ステップの開始時に status を "in_progress" に、完了時に "done" に更新
- セッション開始時は必ず project_status.yaml を読んで、前回の続きから再開する

### 2. 機能単位で処理する
- バックログの1アイテム（1機能）を処理の基本単位とする
- 1機能の全工程（review-guide まで）が完了してから次の機能に進む
- **人間レビューを待つかどうかは Tier の `autonomy` が決める**（`review_tier_definition.yaml`）。
  S/A は `human_checkpoints`（S: 設計承認＋マージ前／A: マージ前）で停止し、人間レビュー完了まで次に進まない。
  B/C/D は review_map を残して次の機能へ進んでよいが、**人間レビュー待ちの滞留は
  `orchestration.auto_mode_flow.max_pending_human_reviews`（既定 3）まで**。超えたら停止して消化を待つ
  （auto mode で AI が自走する分、「人が立ち止まる地点」を Tier で明示する）

### 3. Gate判定
- Gate 1（設計レビュー）: 設計完了後、要件カバレッジ・矛盾・曖昧性をチェック
- Gate 2（整合性チェック）: 実装＋テスト完了後、設計書⇔コード⇔テストの突合
- Gate 3（差分レビュー）: review-guide 後・マージ前に `/code-review` で変更差分を敵対的にレビュー。
  **強制ゲートではなく、フレームワークが適切なタイミングで実行を「提案」する**（CI非連携・非ブロッキング。
  実行可否は常にユーザーが決める）。Tierの `code_review.effort` と `code_review_risk_signals` で
  提案する深さを自動決定。S/A はデフォルトで提案、B 以下は risk_signals 該当時に提案
- 各Gateのやり直し上限は3回。超えたらユーザーにエスカレーション

### 4. 成果物の保存場所
```
project_root/
├── .orchestrator/
│   ├── project_status.yaml
│   ├── setup.json         # 最初の聞き取りの答えと、使うモジュール（scripts/factory_setup.py で生成）
│   └── stack-profile.md   # アクティブなスタックプロファイル（起動/テスト/fake等の具体）
├── docs/
│   ├── setup-plan.md      # 人が準備する開発環境の一覧（同上）
│   ├── requirements.md    # 要件定義書（Phase 0で生成）
│   ├── backlog.html       # プロダクトバックログ（HTML 1ファイルのみ。Markdown は作らない。scripts/backlog.py で更新）
│   ├── design/           # 機能別の設計書
│   ├── test_spec/         # 機能別のテスト仕様書
│   ├── consistency_report/
│   ├── review_map/
│   ├── audit/             # 敵対的監査レポート（audit スキルで生成）
│   └── delivery/          # ステークホルダー向け納品ドキュメント（delivery スキルで生成）
├── src/                   # ソースコード
├── tests/                 # テストコード
├── <依存定義ファイル>      # 本番依存（必須。言語に応じて requirements.txt / package.json / go.mod 等）
├── <dev依存定義ファイル>   # 開発用依存（必須。requirements-dev.txt / devDependencies 等）
├── Dockerfile             # コンテナ定義（必須・言語非依存）
├── docker-compose.yaml    # コンテナ構成（必須・言語非依存）
└── .dockerignore
```

依存定義とロックファイルは**言語ごとに変わる**が、Docker（Dockerfile + docker-compose）は
再現性担保のため**言語を問わず必須**とする。

#### バックログは HTML のみで管理する（`docs/backlog.html`）
- **Markdown のバックログ（`docs/backlog.md`）は作らない・残さない**。既存があれば
  `python3 scripts/backlog.py import-md docs/backlog.md` で一度だけ移行し、旧ファイルは削除する。
- 表示（未完了/完了・優先度・Tier・種別の絞り込み、検索、並べ替え、進捗、詳細展開、ダーク/ライト、
  file:// で開ける自己完結）はフレームワーク所有のテンプレート `templates/backlog/backlog.html` が担保する。
  **データは HTML 内の JSON（`<script id="backlog-data">`）**。利用者が UX を自作する必要はなく、作り直してもいけない。
- **人も AI も HTML を手で編集しない**。追加・更新・ステータス変更・TD 起票はすべて `scripts/backlog.py`
  （`init` / `add` / `update` / `set-status` / `list` / `validate` / `render`）で行う。CLI は書込み前に
  スキーマ検証し、通らなければ**書かずに止まる**（壊れたバックログを「正常」として保存しない＝誠実性）。
- 件数・完了率は表示時にデータから計算する（手書きのサマリーを置かない）。
- `.orchestrator/project_status.yaml`（再開用の工程状態）と `docs/backlog.html`（ビジネス面のバックログ）の
  ステータスは**同じ操作で同時に更新**し、食い違わせない。

### 5. Skill呼び出し順序
0. `setup-interview` — **最初の聞き取り（初回だけ）**。新しいプロジェクトで `.orchestrator/setup.json` が
   無ければ、要件定義より先に行う。目的・予算・使うツール・任せたい範囲を AI から質問し、使うモジュールと
   「人が準備すること」の一覧を作る。利用者は何を組み合わせればよいかを知らない前提で進める。
   契約・支払い・ログインは人が行う。この計画は承認ではない
0. `requirements` — 要件定義（対話型。ユーザー承認まで次に進まない）。承認後、機能一覧を
   `scripts/backlog.py add --from-json` で `docs/backlog.html` に登録する。
   任意で顧客への要件確認用スライド（Gamma取り込み用）を生成できる（スコープ合意用。書式は delivery が真実源）
1. `orchestrate` — パイプライン開始・再開時に最初に呼ぶ（`docs/backlog.html` の `init` もここ）
2. `design` — 設計書生成
3. `consistency-check` — Gate 1（設計レビュー）
4. `implement` — ソースコード生成
5. `test-design` — テスト仕様書生成（4と並列可）
6. `consistency-check` — Gate 2（設計⇔コード⇔テスト突合 + Tier判定妥当性検証）
7. `review-guide` — テスト手順書生成（`review_tier_definition.yaml` に基づくTier自動判定 + Gate 3 推奨 effort 算出）
8. `/code-review` — **Gate 3（マージ前の敵対的差分レビュー）**。review-guide が算出した
   Tierの `code_review.effort` での実行を**フレームワークがユーザーに提案する**（強制ではない）。
   - S=max / A=high / B=medium / C=low_or_skip / D=skip（`review_tier_definition.yaml`）
   - `code_review_risk_signals`（catch変更・成功判定・サービス間契約・認証/認可・成功メッセージ経路・
     不可逆な外向き処理）に該当したら effort を1段引き上げ。`skip_signals`「のみ」の差分はスキップ
   - **S/A はデフォルトで提案**（`code_review_proposed_by_default`）、B 以下は risk_signals 該当時に提案。
     いずれも**実行可否はユーザーが決める**（CI非連携・非ブロッキング。マージ可否は人間が最終判断）
   - 位置づけ: Gate 2（縦整合）・audit（全域・定期）が拾えない**差分単位の潜在バグ**を埋める第三層。
     多くの実バグを摘出できるため提案として組み込むが、毎回の強制実行はしない

オンデマンド（パイプライン外・必要時に単発実行）:
- `audit` — 敵対的コードベース監査（機能開発が一巡したとき・リリース前・定期実行。
  Gate とは別物: 機能単位ゲートでは検出できない境界間・並行性・IDOR・偽成功バグを、
  観点ラブリック L1〜L9 ＋ 並列サブエージェント全読み ＋ 敵対的再検証の反証探索で検出し、
  （高価値レンズ L1/L2/L3・L4 は観点内蔵の専門サブエージェント `.claude/agents/` を活用して再現性を上げ）、
  バックログに TD 起票する。consistency-check（Gate 2＝機能内の縦整合）に対する二層防御。
  **パイプラインの Gate には組み込まない**（毎機能実行はコスト過剰。機能 3〜5 件ごと・
  リリース前・四半期のいずれか早い方で実行）。監査スキル自身は修正しない — 起票 →
  ユーザーが優先度判断 → 別ブランチで修正）。
  **定期実行の自動化（任意）**: `templates/scheduled-audit.yml` を導入者が自分の repo にコピーすると、
  cron で audit を回し結果を PR で起票できる（opt-in・self-hosted・実行ごとに API 課金）。
  中央監視ではなく導入者が自分の API キーで回す。既定は四半期。
- `security-report` — ステークホルダー向けセキュリティ証跡レポート生成
- `quality-report` — ステークホルダー向け品質レポート生成（テスト・バグ・ゲート通過状況）
- `delivery` — 納品ドキュメント一式を `docs/delivery/` に集約（上記2つ＋設計サマリー＋Gamma取り込み用スライドを内包）。
  任意で集約レポートを claude.ai の **Artifact**（共有Webページ）として公開できる（opt-in・外部公開・機密除外。Markdown が正）

### 6. 差し戻し時のルール
- 問題点と修正方針を具体的に指示に含める
- feedback_historyに全履歴を残す（同じ指摘の繰り返しを防ぐ）
- 差し戻し先は問題の原因に応じて最小限の工程に戻す

### 7. セキュリティ（レベル2 / 無料ツールのみ）
生成物はリポジトリのセキュリティCI（`.github/workflows/security.yml`）で品質ゲートにかかる。
コード・依存を生成する際は次を守る:
- ハードコードされたシークレットを出力しない（Gitleaks/TruffleHogでブロックされる）
- 実在性が確認できないパッケージを追加しない（slopsquatting対策）。依存追加前に **Context7 MCP**
  （`resolve-library-id` で実在性、`query-docs` で最新API）をベストエフォートで照合する（ハードゲート
  ではない加算レイヤー）。解決不能は自動却下せず「要確認」フラグ。使えない環境（クォータ超過等）は
  従来ルールにフォールバックし、**「Context7 未照合」を可視化する**（照合済みと誤認させない＝偽成功防止）。
  クエリはライブラリ名等の一般情報に限定（守秘）。詳細は `implement` スキル参照
- 機密ファイル（.env, *.pem, *.key 等）は `.claude/settings.json` の `permissions.deny` で読み取り禁止
- 構成の全体像は `docs/security/LEVEL2_SECURITY.md`

### 8. Git の役割分担・ブランチ戦略（最初にユーザーと合意する）
どこまで AI（Claude Code）が git を操作するか・どうブランチを分けるかは人・案件で異なる。**認識のズレと
勝手なマージを防ぐため、最初のコミットに入る前にユーザーと合意し、その範囲を超えない。** 未合意なら保守的に
倒し、範囲外の操作は実行せず「提案」に留める。この合意は Rule 9（権限ポスチャ）とともに、初期化時の
**作業合意インタビュー**（`orchestrate` 4-5）で一度に決め、`.orchestrator/working-agreement.md` に記録する。

- git の役割（ユーザーに確認する境界の例）:
  - (a) **コミットまで**（push はユーザーが実施）
  - (b) **ブランチ push ＋ PR 作成まで**（マージはユーザーが最終判断）← 未指定時の推奨デフォルト
  - (c) **マージまで自走**（merge / squash の別・ブランチ削除の要否も合わせて合意）
- ブランチ戦略（既定は**機能別**。パイプラインの「1機能ずつ」と一致し PR も機能単位でレビューしやすい）:
  - **機能別（既定）**: バックログ1機能=1ブランチ（`feat/F-XXX-<短い名前>`）
  - **フェーズ/まとめ**: 関連する複数機能を1ブランチ／**単一作業ブランチ**: `work` 1本／**main 直（非推奨・使い捨てのみ）**
- **main への直接 push・マージ・force push は外向き/不可逆寄りの操作**。明示の合意がない限り実行せず提案に留める。
  デフォルトブランチにいるときは、まずブランチを切ってから作業する。
- コミット・push・PR 作成は、ユーザーが依頼したとき、または合意済みの範囲内のときだけ行う（勝手にコミットしない）。
- 合意した内容（git 役割・ブランチ戦略・その他）は `.orchestrator/working-agreement.md`（人間可読の真実源）と
  `feedback_history`（変更履歴）に記録し、以降その前提で動く。指示が無ければ引き継ぎ、変えたくなったら再合意する。

### 9. 権限ポスチャ（最初にユーザーと合意する）— Claude Code の auto mode を正とする
このフレームワークは多くの人が使う。リスクを受容して全許可したい人も、情報漏洩を防ぎたい企業もいる。
**どこまで AI に自動承認を委ねるかは人・案件で異なるため、最初の作業に入る前にユーザーとポスチャを合意し、
その範囲を超えない。** ユーザーからの指示が無ければ、**前回合意した（永続化された）ポスチャを引き継ぐ**。
永続値が無ければフックは最も保守的な `conservative` 相当で動く（Rule 8 と同じ「一度合意し、記録し、超えない、
変えたければ再合意する」型）。

**前提の更新**: このポスチャ機構は Claude Code に auto mode（分類器による自動承認）が無い時代の近似として
作られた。現在は **auto mode が Claude Code の組み込み既定**（ターミナル起動・v2.1.283+）であり、本フレームワークは
**auto mode を正（authority）として扱う**。フックが足すのは「分類器が何と言おうと拒否する deny フロア」と
観測レシートであり、分類器と競合する allow は出さない。

- 選べるポスチャ（**deny フロアは全ポスチャ・全モードで常時有効**＝これが auto / permissive を責任もって提供できる前提）:
  - **auto**（推奨・新規プロジェクトの既定）: Claude Code の auto mode 分類器に任せる。フックは allow を出さず、
    フロアと観測のみ。セッションが実際には auto mode でない（利用不可・管理者が無効化・別モードで起動）ときは
    conservative 相当で動き、**初回に systemMessage でその旨を明示**する（「自動承認されているつもり」にさせない）。
  - **conservative**（企業・情報漏洩防止向け）: **リポジトリ単位で Manual を強制する**。`apply_posture.py --posture conservative`
    がプロジェクトの `.claude/settings.json` に `permissions.defaultMode: "default"` を書き、クローンした全員に効く
    （上書きできるのは `--permission-mode` フラグと managed settings だけ）。フックは自動承認せず、deny フロア＋観測のみ。
    組織として auto mode を禁止するなら managed settings の `disableAutoMode` を併用する。
  - **balanced** / **permissive**: auto mode が**使えない**環境向けの近似（可逆操作のみ／フロア以外すべてをフックが承認）。
    auto mode セッションでは allow を出さず分類器に委ねる（初回に通知）。
- **非対称性: リポジトリは権限を「締める」ことはできるが「緩める」ことはできない**。`"default"`（Manual）はプロジェクト設定から
  有効で、設定優先順位は managed > CLI > プロジェクト > ユーザー。一方 **auto mode を「デフォルト」にするのはユーザー（人）の操作**:
  `permissions.defaultMode: "auto"` は**プロジェクトの `.claude/settings.json` では無効**（かつユーザー設定の defaultMode まで無視される）。
  有効なのは `~/.claude/settings.json`・managed settings・`claude --permission-mode auto` のみ。エージェントは
  自分の権限を上げる設定変更を行わず、`scripts/apply_posture.py --set-user-default-mode auto` 等を**提案**する。
  プロジェクトの settings.json に `defaultMode: "auto"` を書かない（`apply_posture.py` が検出したら警告する）。
- ポスチャは `.orchestrator/permission_posture.json` に永続化し、PreToolUse フック（`permission_gate.py`）が
  毎回読む。読めない・壊れている・未知値のときは最も安全な `conservative` にフォールバックし、その旨を
  **必ず可視化する**（loud。`honesty_check.py` と同じ「無音で劣化させない」原則）。
- **deny フロア（`.claude/hooks/policy.py` + `deny_guard.py`）はポスチャ・モードに関わらず常時有効**: 不可逆・外向き・
  自己権限昇格（`rm -rf` / force push / sudo / `.env` 書込 / `curl|sh` / 特権定義ファイル `.claude/settings.json`・
  `.claude/hooks/`・`.git/hooks/` への書込）は auto mode でも permissive でも拒否する（skills/agents 等の振る舞い定義は対象外）。
  独立フック（allow を一切出さない）として残すことで、分類ロジックにバグが出てもフロアは破れない
  （hook の `deny` と `permissions.deny` は分類器より先に評価される／宣言的 `permissions.deny` は前方一致 glob で弱いので regex フロアの代替にはならない）。
  `permissions.ask` の操作と、守るブランチ（`main`・ステージング等）への push は auto mode でも必ず人に聞く。
  作業ブランチへの push は聞かない（`permission_gate.py` が push 先を見分ける）。Rule 8 で「コミットまで」と合意したときは、
  `permission_posture.json` に `"protected_branches": ["*"]` を書き、すべての push を確認する。
- **分類器への意図伝達（任意）**: 分類器はプロジェクトの CLAUDE.md（本ファイル）を読むので、ここに書いた運用ルールは分類器の
  判断材料にもなる。クロスプロジェクトのルールは `templates/auto-mode-rules.json` を
  `scripts/apply_posture.py --install-auto-mode-rules` で `~/.claude/settings.json` の `autoMode` にマージできる（opt-in・
  `[AI Orchestrator]` 接頭辞で除去可能・散文なので deny フロアの代替にはならない）。
- 合意したポスチャは `feedback_history` に記録し（監査証跡）、以降その前提で動く。**変えたくなったら再合意する**。
- 観測レシート（`~/.claude/receipts/*/l1-shadow.jsonl`）はコマンド列を含むため**コミットしない**（`.gitignore`）。
  秘密は書き込み前に `policy.redact()` でマスクする。溜まったレシートは `scripts/analyze_l1.py` で
  「毎回 yes している可逆コマンド」を allow-list 候補として抽出できる（貼る前に人が精査）。詳細は
  `docs/security/PERMISSION_POSTURE.md`。
