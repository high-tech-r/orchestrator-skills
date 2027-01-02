# Software Factory for Claude Code

## ソフトウェアファクトリーとは

**人の承認や付き添いをできるだけ減らし、AI が自律的にソフトウェアを開発する仕組みです。**

作りたいものを伝えると、Claude Code が設計、実装、テスト、照合まで進めます。人がするのは、**最初の環境を整えること、AI が文書にまとめた方向性や判断事項に答えること、成果物を確認すること** です。

[まず試す](#まず試す) · [使い方](docs/guide.md) · [既存のプロジェクトに入れる](docs/installation.md) · [English summary](#english-summary)

> お試し版（v0.1 系）です。本体は Claude Code の定額プランで使えます。

## 頼んでから、できるまで

> イベント予約サイトを作りたいです。一覧で残り枠が分かるようにしてください。

こう頼み、条件をいくつか添えて、実際に作らせたものです。

<img src="docs/images/event-booking.png" alt="イベントの一覧。残り15人、残り3人、満席と表示され、空きのあるイベントには申し込み欄がある" width="480">

| 工程 | 実際に起きたこと |
|---|---|
| 要件 | 2つの機能に分け、頼んだ内容にない4点（再起動したら申し込みを消すかなど）を質問して、承認を待った |
| 設計と照合（Gate 1） | 定員を超えたデータの扱いに矛盾を見つけ、設計を直した |
| 実装とテスト | 33件のテストを作って合格。残り3人に20件を同時に申し込んでも、成功は3件だけ |
| 実装の照合（Gate 2） | 設計書に書かれていない設定を見つけ、設計書に書き足した |
| 人の確認 | 見る場所と試し方を手引きにまとめ、定員を扱う機能は取り込む前で止まった |

AI の作業は約14分でした（1回だけの記録）。この見本では AI が要件の承認を代行し、人の確認はまだです。

**[動かし方と、設計書・テスト・照合の記録を見る](docs/examples/event-booking/README.md)**

## まず試す

必要なのは Claude Code、Python 3.10 以上、Git です。作ったアプリを動かすときは Docker も使います。動作を確かめたのは WSL2（Ubuntu）だけで、Mac は未確認です。

```bash
git clone https://github.com/high-tech-r/software-factory.git my-app
cd my-app
claude
```

起動したら、作りたいものを普通の言葉で伝えます。

> イベント予約サイトを作りたいです。一覧で残り枠が分かるようにしてください。まずは追加費用なしで、必要な準備を教えてください。

AI が目的、予算、使えるツールを質問します。分からない質問には「分からない」と答えて構いません。最初の成果は、人が準備することをまとめた `docs/setup-plan.md` です。契約、支払い、ログインは人が行います。

作ったものは、この `my-app` フォルダにできます。自分の GitHub に置くときは、送り先（`origin`）を自分のリポジトリに変え、README も自分のものに書き換えてください。MIT License の表示は残してください。

すでにあるプロジェクトには、上書きせずに中身を合わせて入れます。[導入の手順](docs/installation.md)

## AI に直接頼むのと何が違う？

AI に直接頼んでも、計画やテストはできます。Software Factory では、**何を記録し、どう品質を確かめ、いつ人の判断を仰ぐかが、最初から開発手順に組み込まれています。**

| 場面 | AI に直接頼む場合 | Software Factory の標準手順 |
|---|---|---|
| 開発の計画 | 必要に応じて AI に計画を頼む | 要望を機能に分け、依存関係と完成の条件を一覧に残す |
| 品質の確認 | 依頼内容やプロジェクトの設定に沿ってテストする | 設計・コード・テストを突き合わせ、要件の抜けやテストで確かめていない動作を探す |
| 人のレビュー | いつ確認を求めるかを指示や設定で決める | リスクに応じて、人の確認を待つ工程を決める |

人の確認を待つ場所は、機能のリスク（Tier）で変わります。**S（決済や認証など）** は設計後と取り込み前、**A（外部サービスとの連携など）** は取り込み前に待ちます。**B・C・D** は確認の手引きを残して次へ進み、確認待ちは既定で3件までです。

AI による照合にも見落としはあり得ます。最後は人が成果物を確認します。

## 必要に応じて足せるもの

始めるときに選ぶ必要はありません。最初の質問への答えに合わせて、AI が提案します。

| 作るもの | 足せる機能 |
|---|---|
| Web サービス | 確認用サーバーへの配備、公開後の監視（試用版） |
| スマホアプリ | 内部テスト用ビルドの依頼（試用版） |
| ゲーム | 絵、音、3Dモデルの生成と取り込み（試用版） |
| 受託開発・SIer の案件 | セキュリティの自動検査、品質の報告書、納品資料 |
| 長い作業を任せたいとき | Docker で隔離した作業場、Codex への依頼、夜間運転（試用版） |

試用版には、実際のサービスでまだ試していないものもあります。[一覧と、試した範囲](docs/modules.md)

練習課題159件の連続試験では、113件を提出し、すべて外部のテストに合格しました。残る46件は途中で止まっています。[止まった理由と記録](docs/factory/live-verification.md)

## 安全と費用

**会社や受託開発で使う前に確認してください。** AI が読んだコードや文書は、AI の提供元（Claude Code なら Anthropic）に送られます。保存期間や学習への利用は、契約と設定で変わります。[Anthropic の説明](https://code.claude.com/docs/en/data-usage)を読み、顧客の許可を得てから使ってください。

| 心配ごと | 対策と限界 |
|---|---|
| 危険な操作 | 一括削除や強制 push など、決めた操作を拒否します。`main` などへの push は人に確認します。Codex には同じ仕組みが働きません |
| 秘密情報 | `.env` や鍵の読み取りを拒否します。プログラムが自分で開く場合などは防げないので、本物の秘密情報は作業場所に置かないでください |
| 脆弱性とライセンス | GitHub で自動検査し、結果と部品表（SBOM）を残せます。不合格の変更を止めるには、GitHub で検査を必須に設定します |
| 承認の方針 | 「毎回人が承認」を、プロジェクトの初期設定にできます |

これらの対策だけで、安全性や認証取得を保証することはできません。[検査の設定](docs/security/LEVEL2_SECURITY.md) · [自動承認の範囲](docs/security/PERMISSION_POSTURE.md) · [顧客向けの説明文](SECURITY.md)

**費用:** 本体に API キーは不要ですが、テストや再確認でも定額プランの利用枠を使います。GitHub での定期監査は API の利用ごと、3Dモデル生成の選択肢の1つの Tripo は使用量に応じて課金されます。

## 困ったとき・協力したいとき

[Issue](https://github.com/high-tech-r/software-factory/issues) で教えてください。ログインの情報や、プロジェクトの中身は書かないでください。試した環境の報告も助かります。[協力の方法](CONTRIBUTING.md)

仕事で使うときは、内容が途中で変わらないよう[版を固定](https://github.com/high-tech-r/software-factory/releases)してください。質問や不具合への対応の期限はお約束できません。

## English summary

**Software Factory is a development workflow for Claude Code.** You describe what you want; the AI writes requirements, designs, code and tests, then cross-checks them. People set up the environment, answer decisions the AI has written down, and review the result. Riskier features stop for human approval; others leave a review guide and continue.

To try it, clone this repository and run `claude` in it (commands [above](#まず試す)). The core runs on a Claude subscription without an API key. This is an early trial release, tested only on WSL2 (Ubuntu). **Documents, prompts and generated pages are in Japanese**, and most optional modules are experimental. Issues in English are welcome.

## ライセンス

[MIT License](LICENSE)。商用でも、自由に使い、改変し、再配布できます。
