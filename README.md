# AI Orchestrator

**作りたいものを言葉で伝えると、Claude Code が要件の整理、設計、実装、テスト、チェックを順番に進めるフレームワークです。**

受託開発を一人で進めるために作りました。Claude Code にそのまま頼むときとの違いは、次の3つです。

- 毎回同じ順番で進み、**設計書とテストが残る**
- 設計書、コード、テストの食い違いを、途中で AI が照合する
- 大事な場面では止まり、**人の承認を待つ**

## できること

- **会話から要件をまとめる** — AI が質問しながら、要件定義書と機能の一覧を作ります
- **設計書、コード、テストをそろえる** — 1機能ずつ作り、3つの内容が合っているかを確かめます
- **「動いたふり」のコードを探す** — エラーの握りつぶしは書いた直後に検査し、失敗を成功と見せるコードは照合のときに AI が探します
- **危険なコマンドを止める** — 一括削除や強制プッシュなど、決めておいた操作は、自動承認を使っていても拒否します
- **人が確認する場面を分ける** — 重要な機能は承認を待ち、影響の小さい機能は先へ進みます
- **中断しても続きから再開する** — 進み具合を記録し、機能の一覧はブラウザで検索や絞り込みができます
- **顧客向けの資料を作る** — 品質、セキュリティ、設計の報告書と、スライドの原稿を作ります
- **別の AI に作業を任せる（試用版）** — 隔離した環境で Codex などが作業し、承認した範囲の変更だけを受け取ります

## クイックスタート

必要なのは、Claude Code、Python 3、Git です。作ったアプリを動かすときは Docker も使います。

```bash
git clone https://github.com/high-tech-r/orchestrator-skills.git
cd orchestrator-skills
claude
```

起動したら、作りたいものを自分の言葉で伝えます。

```
社内で使う備品予約ツールを作りたいです。
同じ時間帯の二重予約は防ぎたいです。利用者は社員10人ほど。
要件の整理と、技術スタックの提案からお願いします。
```

要件定義書をあなたが承認するまで、AI は設計に進みません。中断したときは「前回の続きからお願いします」で再開できます。

- **料金:** Claude Code の定額プラン（Pro / Max）で使え、API キーは要りません。工程が多いぶん、利用枠は多めに使います。追加の料金や契約が要る機能は、[下の表](#自分に合わせて選べます)に書いています
- **この手順は、試すためのものです。** 成果物は clone したフォルダの中にできます。実際の開発では、次のように自分のリポジトリに組み込んでください

### 既存プロジェクトに組み込む

`CLAUDE.md`、`.claude/`、`scripts/backlog.py`、`templates/backlog/` を自分のリポジトリに入れます。**同じ名前のファイルがあるときは上書きせず、中身を合わせてください。** 先にブランチを切っておくと、差分を見て戻せます。

くわしい手順 → [docs/installation.md](docs/installation.md)

## 自分に合わせて選べます

必須なのは「本体」だけです。設定を変えたり、機能を足したりして、自分の開発に合わせられます。

```mermaid
flowchart LR
    CORE["<b>本体（必須）</b><br>要件定義<br>↓<br>設計<br>↓<br>実装とテスト<br>↓<br>照合<br>↓<br>人の確認<br><br>危険なコマンドの拒否<br>エラー握りつぶしの検査"]

    CORE --- STACK["<b>設定で変える</b><br>言語・フレームワーク"]
    CORE --- AUTH["<b>設定で変える</b><br>AI の自動承認の範囲<br>Git をどこまで任せるか"]
    CORE --- CALL["<b>必要なときに呼ぶ</b><br>全体の監査<br>顧客向けの資料"]
    CORE --- SEC["<b>追加する（推奨）</b><br>セキュリティの自動検査"]
    CORE --- CRON["<b>追加する（任意）</b><br>監査の定期実行"]
    CORE -.- FACTORY["<b>追加する（試用版）</b><br>Software Factory<br>別の AI に作業を任せる"]

    classDef core fill:#0a3069,stroke:#54aeff,color:#ffffff,stroke-width:2px
    classDef builtin fill:#ddf4ff,stroke:#0969da,color:#0a3069
    classDef addon fill:#dafbe1,stroke:#1a7f37,color:#0b3d1a
    classDef trial fill:#fff8c5,stroke:#9a6700,color:#4d2d00,stroke-dasharray:5 4
    class CORE core
    class STACK,AUTH,CALL builtin
    class SEC,CRON addon
    class FACTORY trial
```

濃い青は必須、水色は本体に入っている機能、緑は追加する機能、黄色の点線は試用版です。

| やりたいこと | 使うもの | 別に必要なもの |
|---|---|---|
| 言語やフレームワークに合わせる | [スタックプロファイル](docs/guide.md#スタックプロファイル言語fw非依存の仕組み) | なし |
| AI にどこまで任せるかを決める | [権限ポスチャ](docs/security/PERMISSION_POSTURE.md) | なし |
| 全体のバグをまとめて探す | [監査](docs/guide.md#オンデマンドスキルと自動レイヤー) | なし |
| 顧客に説明する | [納品ドキュメント](docs/guide.md#納品ドキュメントステークホルダーへの説明gamma対応) | スライドにするときは Gamma |
| 秘密の情報の混入や、ライブラリの脆弱性を見つける | [セキュリティ一式](docs/security/LEVEL2_SECURITY.md) | GitHub での設定 |
| 監査を定期的に自動で回す | [定期監査](docs/installation.md#c-定期-audit-の自動化任意opt-in) | Anthropic の API キー（**実行ごとに課金**） |
| Codex などに作業を任せる | [Software Factory（試用版）](#software-factory試用版任意) | Docker、ChatGPT か Claude の定額プラン |

## 1機能ができるまで

機能を1つずつ、次の流れで完成させます。

```mermaid
flowchart TB
    R["要件定義"] -- あなたが承認 --> D["設計"]
    D --> G1{"Gate 1<br>設計の確認"}
    G1 -- やり直し --> D
    G1 -- 合格 --> I["実装とテスト"]
    I --> G2{"Gate 2<br>設計・コード・<br>テストの照合"}
    G2 -- やり直し --> I
    G2 -- 合格 --> RG["確認の手順書"]
    RG --> HR["あなたが動作確認"]
    HR -- 次の機能へ --> D
```

あなたがすることは、主に3つです。

1. 要件定義の質問に答え、要件定義書を承認する
2. 機能ができるたびに、手順書を見ながら動作を確認する（特に重要な機能では、設計の承認もする）
3. AI のやり直しが3回続いたときに、どうするかを決める

くわしい流れと、できるファイルの一覧 → [docs/guide.md](docs/guide.md)

## Software Factory（試用版・任意）

承認した作業を、隔離した Docker コンテナの中の AI に任せ、差分を受け取る拡張機能です。使わなければ、本体の動きは変わりません。

- **AI の仕事:** 決められたファイルだけを変更し、作業ごとのブランチに提出する
- **人の仕事:** 差分を読み、テストを流し、合流するかを決める。**合格や合流は自動で決まりません**

| 使う前に知ってほしいこと | 今の状態 |
|---|---|
| 動作を確かめた環境 | WSL2（Ubuntu）の PC 1台のみ。ほかの Linux は未確認。macOS は対象外 |
| Codex に任せる | 練習と、実際のプロジェクトの作業で成功 |
| Claude Code に任せる | 練習で成功。**フックのあるプロジェクトでは起動しません。本体を組み込んだプロジェクトも当てはまります** |
| 夜間運転 | お試し。短い自動開始1回と、練習用の課題での約2時間48分の連続運転を確認。利用枠を使い切ったときや、複数の夜の継続は未確認 |
| 素材、リリース、配備、インフラ、監視 | 実際の外部サービスでは未確認 |

はじめ方 → [docs/factory/getting-started.md](docs/factory/getting-started.md) ／ 試験の記録 → [docs/factory/live-verification.md](docs/factory/live-verification.md) ／ 配布版 → [Releases](https://github.com/high-tech-r/orchestrator-skills/releases)

## くわしい説明

| 知りたいこと | 文書 |
|---|---|
| 自分のプロジェクトへの入れ方 | [docs/installation.md](docs/installation.md) |
| 開発の流れ、スキル、フォルダ構成 | [docs/guide.md](docs/guide.md) |
| セキュリティの検査と設定 | [docs/security/LEVEL2_SECURITY.md](docs/security/LEVEL2_SECURITY.md) |
| 自動承認の範囲と、拒否する操作 | [docs/security/PERMISSION_POSTURE.md](docs/security/PERMISSION_POSTURE.md) |
| 顧客向けのセキュリティ説明 | [SECURITY.md](SECURITY.md) |
| Software Factory の全体 | [docs/factory/README.md](docs/factory/README.md) |

うまく動かないときは、[Issue](https://github.com/high-tech-r/orchestrator-skills/issues) で教えてください。ログインの情報や、プロジェクトの中身は書かないでください。

## ライセンス

[MIT License](LICENSE) です。商用でも、自由に使い、改変し、再配布できます。
