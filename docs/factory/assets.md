# 素材の生成と取り込み（試用版）

絵、音、3Dモデルを**生成し、機械で検査し、作業ブランチに入れる**モジュールです。運用者が発注の一覧（マニフェスト）を一度承認すれば、途中で人がファイルを受け渡す必要はありません。

```mermaid
flowchart LR
    M["発注の一覧を承認<br>（人）"] --> G["生成"]
    G --> C{"機械の検査<br>寸法・長さ・形式"}
    C -- 不合格（全部で3回まで） --> G
    C -- 合格 --> B["作業ブランチに<br>コミット"]
    B --> R["見た目・音・権利を確認し<br>合流を判断（人）"]
```

**main への合流、push、権利の判断は自動では行いません。** 機械の検査は形式だけを見ます。

## 生成に使えるもの

必要なものだけを選びます。どれも使わず、手元のファイルを取り込むこともできます。

| `generator` | 作れるもの | 必要なもの | お金 | 試した範囲 |
|---|---|---|---|---|
| `codex` | 絵、音楽、効果音、環境音、ナレーション | Codex CLI（ChatGPT でログイン） | ChatGPT の定額プランの枠 | 実物で確認（2027-01-02、練習用リポジトリ、絵、曲、効果音を1つずつ） |
| `command` | 絵、音、3Dモデル | 運用者が用意したプログラム | そのツールによる | 偽のプログラムだけ |
| `comfyui` | 絵、音、3Dモデル | この PC で動く ComfyUI と、ワークフロー | なし（自分の PC の計算） | 偽のサーバーだけ |
| `tripo` | 3Dモデル | Tripo の API キー | **従量課金** | 偽のサーバーだけ |

- `command` は、ほかのツールをつなぐための共通の口です。社内の API、Blender、別の音楽サービスなどは、短いプログラムを1つ書けばつながります
- `comfyui` と `tripo` は、よく使われるツールの接続例です。使わなければ何も起きません
- 生成元は素材ごとに1つです。失敗しても、別の生成元へ自動で切り替えません。クレジットの購入もしません
- Codex で音を作れるかは、ChatGPT のプランと提供状況で変わります。使えないときは「保留」になり、成功とは報告しません

## 使い方

Codex で絵と曲を作る例です。見本は [assets.example.json](../../templates/factory/assets.example.json)。

1. [作業の振り分け](worktrees.md)の一覧に、素材用の機能を `"kind": "asset"` で登録します。`provider` は生成元に合わせます: `codex` は `chatgpt`、`comfyui` は `comfyui`、`tripo` は `tripo`、`command` と手元のファイルは `other`。
2. 素材の一覧を、リポジトリの外の非公開の場所に作ります。

```json
{
  "assets": [
    {
      "id": "A-001", "feature": "F-201", "kind": "image", "target": "assets/new/star.png",
      "prompt": "Cheerful golden star for a puzzle game.",
      "rights_notes": "Original", "references": [],
      "spec": {"width": 512, "height": 512, "alpha": "required"},
      "automation": {"generator": "codex", "review": "before_merge"}
    }
  ]
}
```

3. 登録して、実行します。

```bash
python3 scripts/factory_assets.py --root "$ROOT" init --manifest /absolute/assets.json
python3 scripts/factory_assets.py --root "$ROOT" auto --feature F-201
python3 scripts/factory_assets.py --root "$ROOT" report
```

`auto` は、機能の素材を全部作り、検査し、作業ブランチへ1つのコミットとして入れます。終了コードは 0 が提出済み、2 が「何かを待っている」、1 が停止です。同じ機能でもう一度実行しても、二重には入りません。夜間運転は素材の生成を始めません。時間を決めて動かすときは、このコマンドを自分で登録します。

### 人が見るタイミング

`review` で、素材ごとに選びます。

| 値 | 動き |
|---|---|
| `before_merge` | 検査に通れば作業ブランチまで進む。人は合流の前に見る。まだ見ていない素材は、コミット名と `human_review_pending` に残る。見たあとに `approve` で記録する |
| `before_publish` | 検査のあとで止まる。`approve` で承認するまで、ブランチに入らない |

## 生成元ごとの設定

### Codex

`{"generator": "codex", "review": "..."}` だけです。絵は参照画像を5枚まで渡せます（絶対パスと SHA-256 を承認）。

- Codex は空のフォルダと読み取り専用の環境で動き、プロジェクトの中身は渡しません。API キーも渡しません
- 受け取るのは、Codex の絵と音の道具が実際に返したファイルだけです。「作りました」という文章は証拠にしません
- 絵は生成元が大きさを決めるため、指定の寸法へ縮小します。拡大と、縦横比の変更はしません。合わなければ不合格です

### ほかのツール（`command`）

```json
{"generator": "command", "review": "before_publish",
 "program": {"path": "/absolute/make_model.py", "sha256": "..."},
 "env": ["MY_TOOL_KEY"], "seconds": 900, "max_starts": 1}
```

プログラムは `<path> REQUEST.json OUTPUT` の形で呼ばれます。`REQUEST.json` には種類、指示、仕様、参照画像のパスが入ります。できたファイルを `OUTPUT` に書き、終了コード 0 で終えてください。

- 書いた名前の環境変数だけを渡します。値は一覧に書きません
- 承認したあとにプログラムが変わると、実行しません
- **隔離はされません。** 運用者の権限で動くので、中身を確かめたものだけを登録します
- 有料のツールでは `max_starts` を 1 にし、金額の上限はそのツール側で設定します

### ComfyUI

```json
{"generator": "comfyui", "review": "before_merge", "url": "http://127.0.0.1:8188",
 "workflow": {"path": "/absolute/workflow_api.json", "sha256": "..."},
 "prompt_node": ["6", "text"], "seed_node": ["3", "seed"], "output_node": "9"}
```

ワークフローは ComfyUI の「API 形式」で書き出します。つなげるのは、同じ PC の ComfyUI だけです。音が圧縮形式で返るときは、WAV への変換に `ffmpeg` を使います。使うモデルのライセンスは、運用者が確かめます。

### Tripo（従量課金）

```json
{"generator": "tripo", "review": "before_merge", "model": "v3.1-20260211", "max_credits": 60}
```

一覧のいちばん外側に、合計の上限 `"paid_credits": 300` も書きます。キーは環境変数 `TRIPO_API_KEY` で渡し、記録には残しません。参照画像を1枚付けると、絵から3Dモデルを作ります。

- 1件の見込み（`max_credits`）を足すと合計の上限を超えるときは、**依頼する前に止まります**。`report` の `committed` が使った分、`assumed` がそのうち実際の数が分からず上限で数えた分です
- `max_credits` は見込みで、Tripo の請求を途中で止めるものではありません。確実な上限は、Tripo に入れておくクレジットの量で決めます
- 待っている間に止まっても、同じ依頼の続きを待ちます。**二重に依頼しません。** 依頼が届いたか分からないときは止まります。Tripo の画面を確かめて `abandon` で閉じ、請求がなければ `--not-charged` を付けます
- 検査に落ちたモデルは、承認した回数と合計の上限の中で、もう一度**有料で**作ります。1回だけにしたいときは、合計の上限を1件分にします

## 手で作ったファイルを取り込む

Suno、Blender、外注などで作ったファイルは、`provider` を `other` にし、`automation` を書かずに登録します。

```bash
python3 scripts/factory_assets.py --root "$ROOT" ingest --asset A-003 \
  --input /absolute/song.wav --surface operator_supplied --session-ref "作ったツールと日付"
python3 scripts/factory_assets.py --root "$ROOT" approve --asset A-003 --sha256 "$SHA" --evidence "試聴と権利を確認"
python3 scripts/factory_assets.py --root "$ROOT" publish --feature F-203
```

ChatGPT の画面で作るときは、`request` で指示文を出し、`ingest` に `--surface chatgpt_web --subscription-only-confirmed` を付けます。

## 機械の検査

| 種類 | 形式 | 見るもの | 見ないもの |
|---|---|---|---|
| 絵 | PNG（8ビット RGB / RGBA、4096×4096 まで） | 壊れていないか、寸法、透過 | 絵の内容、画風 |
| 音 | WAV（PCM、128 MiB・600秒まで） | 長さ、音量、音割れ、チャンネル | 曲の良し悪し、ループの継ぎ目。[くわしく](audio.md) |
| 3D | GLB（glTF 2.0、128 MiB まで） | 壊れていないか、三角形の数、大きさ、テクスチャの有無、外部参照がないこと | 形、向き、縮尺、骨組み、動き |

MP3、AAC、WebP、FBX などへの変換は、プロジェクト側の作業です。

## 安全のための決まり

- 既にあるファイルは上書きしません。承認した範囲の外にも書きません
- 検査したファイルと、コミットされたファイルが同じことを SHA-256 で確かめます
- 生成は素材1つにつき3回までです。始まったあとに失敗した回も数えます。設定の間違いで始まらなかった回は数えません
- 回数を使い切っても、手で作ったファイルを `operator_supplied` で取り込めます
- 途中で止まった素材は `abandon --asset A-xxx --evidence "..."` で閉じます
- 記録は `ROOT/assets/` に残ります。指示文や取得元が入るので、公開しないでください
- Tier S は設計の承認が、S / A は合流前の人の確認が必要です。Gate 2 とプロジェクトのテストも、ふだんどおり行います
- 他人の曲、絵、キャラクター、声をまねる指示は書かないでください。公開前に、生成元の規約と権利を確かめるのは人です
