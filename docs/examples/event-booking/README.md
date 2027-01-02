# 見本: イベント予約サイト

Software Factory の標準手順で、Claude Code が要件定義からテストまで作ったものです（2027-01-02、`main` の 301e61f）。**公開用のサービスではありません。** このPCの中だけで試してください。

![残り15人、残り3人、満席の3つのイベントを表示した一覧](../../images/event-booking.png)

## 動かす

Docker が必要です。リポジトリの最上位で実行します。

```bash
cd docs/examples/event-booking
docker compose up -d --build --wait
```

`http://localhost:8000` を開きます。8000 番が使用中なら、`APP_PORT=8010 docker compose up -d --build --wait` のように番号を変えます。

```bash
docker compose exec app python -m unittest discover -s tests/event_booking
docker compose down
```

## 頼んだこと

> イベント予約サイトを作りたいです。一覧で残り枠が分かるようにしてください。追加費用なしで進めてください。

ほかに、見本のイベントを3件にすること、名前だけで申し込めること、定員を超えないこと、ログインや決済を作らないことを伝えました。

## 残った記録

| 工程 | 記録 |
|---|---|
| 最初の質問と準備 | [setup-plan.md](docs/setup-plan.md) |
| 要件 | [requirements.md](docs/requirements.md) と、機能の一覧 `docs/backlog.html`（ダウンロードしてブラウザで開く） |
| 設計 | [F-001](docs/design/F-001.md)、[F-002](docs/design/F-002.md) |
| テスト仕様書 | [F-001](docs/test_spec/F-001.md)、[F-002](docs/test_spec/F-002.md) |
| 照合の報告 | F-001: [設計](docs/consistency_report/F-001_gate1.md)、[実装](docs/consistency_report/F-001_gate2.md)／F-002: [設計](docs/consistency_report/F-002_gate1.md)、[実装](docs/consistency_report/F-002_gate2.md) |
| 人が確認するための手引き | [F-001](docs/review_map/F-001.md)、[F-002](docs/review_map/F-002.md) |

## 結果

- 要件定義までに約1分、設計からテストまでに約12分かかりました。1回だけの記録で、作るものや環境によって変わります。
- AI は、頼んだ内容になかった4点（再起動したら申し込みを消すかなど）を、案を付けて質問し、承認を待って止まりました。
- 1つ目の機能は、設計の照合と実装の照合で1回ずつ不合格になり、直してから進みました。
- 自動テスト33件に合格しました。残り3人のイベントに20件を同時に申し込むと、成功は3件だけでした。この確認は、作った AI とは別に、見本をまとめた AI（Claude）も自分で起動して行いました。

## 確かめていないこと、分かっている制限

- **要件は、利用者から見本づくりを任された AI が承認しました。** 人による確認はまだです。2つ目の機能（Tier A）は、本来の手順では、人が確認するまで取り込めません。
- 照合も、作ったのと同じ AI が行いました。マージ前の追加のレビュー（Gate 3）は行っていません。
- 完了画面を読み込み直して再送信すると、もう1件申し込まれます。同じPCで開いた別のサイトからも、申し込みを送れます。公開するなら対策が必要です。
- 画面は Chromium だけで確認しました。

公開にあたり、この説明を足し、置き場所に合わせて手引きのフォルダ名を直しました。再開用の工程の記録（`.orchestrator/`）は載せていません。それ以外は、作られたままの内容です。
