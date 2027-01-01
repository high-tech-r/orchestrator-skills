---
name: asset-generate
description: Prepare original asset generation requests for Codex built-in image generation under a ChatGPT subscription. Operator-mediated generation, PNG validation and scoped asset publication in the Factory POC.
---

# 素材生成（準備・手動検証）

1. 既存素材を再利用できるか確認する。必要な場合だけ、寸法・形式・画風・参照画像・出力先・受入条件を明示する。
2. 人が承認したイメージ仕様と参照素材だけを送信する。
3. ChatGPT契約でログインした Codex の対話モードで `$imagegen` を明示する。組み込み画像生成のみを許可する。APIキー・外部画像サービス・別の画像生成手段へのフォールバックは禁止。
4. 新規の一時出力を目視し、実際のファイル形式、寸法、透過、内容を確認する。元の素材を上書きしない。
5. 既存の素材加工・テストを実施し、出典と受入結果を記録する。承認された素材だけを組み込む。

非対話の built-in imagegen 経由で、従量課金なしに画像ファイルを取得できることは未検証。本POCのキューは image_generation を保留する。未生成・仮画像・テキスト出力を成功と扱わない。利用枠到達時は保留する。Phase 6の素材キューは発注・実ファイル取込・検証・人間承認・差分コミットを扱う。自動取得は未検証につき行わない。詳細: [assets.md](../../../docs/factory/assets.md)。
