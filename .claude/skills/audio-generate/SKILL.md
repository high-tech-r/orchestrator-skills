---
name: audio-generate
description: Prepare and review original BGM, sound effects, ambience and narration using ChatGPT/Codex subscription sound generation. No paid API fallback.
---

# 音素材制作（サブスクリプション、手動連携）

1. 既存の音素材を優先する。必要な場合は種類（BGM / SE / 環境音 / ナレーション）、用途、テンポ・楽器・感情・タイミング、長さ、ループ、チャンネル・サンプルレート、音量、出力場所、組み込み条件を決める。
2. BGMはオリジナルのインストゥルメンタル、必要なSEやナレーションはオリジナルとして指示する。既存曲の再現・特定アーティストの模倣・歌唱・歌詞・声のクローンは要求しない。既存のユーザー提供音素材は生成とは分けて扱う。
3. 利用枠内のChatGPT/Codex Sound機能で生成する。利用上限到達時は保留。外部サービス・API・追加利用クレジット・自作波形で勝手に代替しない。音声の参考ファイルをSound生成への入力にはしない。
4. 新しいファイルを一時領域に保存し、実物の存在・出典・生成指示・ハッシュを記録する。元データを上書きしない。
5. PCM WAVでは `scripts/audio_asset_check.py` で仕様チェックする。check成功は聴感の合格を意味しない。試聴してループ境界、ノイズ、雰囲気、音量バランス、セリフ内容、必要なタイミングを検証する。
6. プロジェクトの既存音素材変換・加工・ゲーム内テストを通す。承認された結果だけを反映する。

2026-12-29時点の公式情報では有料ChatGPTのWeb/desktopでサウンド生成（インストゥルメンタル、SE、環境音、合成音声、高音質ステレオ）が提供される。API提供なし。WSL2のCodex CLI非対話からのSound呼び出しと音ファイル返却は未検証のため、キューの audio_generation は保留する。音声生成に成功していない場合は成功と報告しない。

参照: [公式Help](https://help.openai.com/ja-jp/articles/20001764-generating-sound-in-chatgpt-and-codex)、[音素材仕様](../../../docs/factory/audio.md)

Phase 6では [素材キュー](../../../docs/factory/assets.md) を用い、ChatGPT web/desktopでのSound生成・実ファイルの受け渡し、PCM WAVチェック、試聴承認、ハッシュ検証、機能別コミットまでを記録する。生成は手動連携、非対話CLIは未検証。
