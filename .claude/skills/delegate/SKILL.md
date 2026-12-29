---
name: delegate
description: Opt-in independent external review with the existing Codex ChatGPT login; no API fallback. Use only after the operator has approved the selected data and scope.
---

# 外部AIへの委譲（Factory POC）

既存パイプライン・Tier・Gate 1/2/3 は変更しない。既存の Gate 3 提案または明示依頼時だけ使う。

1. 作業合意に委譲先・対象機能・外部サービスに送信できる情報の範囲・停止点を記録する。
2. 承認された差分や設計書の抜粋を機密除去済みUTF-8ファイル（256 KiB以内）として準備する。秘密・顧客データ・未承認のファイルを含めない。AIが自己承認してはならない。
3. `python3 scripts/agent_bridge.py review --input /absolute/approved-snapshot.txt` を実行する。
4. 出力の status と review.verdict を別々に確認する。reviewed は外部レビュー結果が検証できたことのみ。pass でも既存 Gate の PASS への自動転記は禁止。changes_requested は根拠を現物で照合して差し戻す。inconclusive・blocked・failed・timed_out は未検証として報告する。
5. 実行結果を既存の consistency_report / review_map に紐付ける。機密を含むログはコミットしない。

夜間に複数の承認済みスナップショットを処理するには `python3 scripts/factory_queue.py --manifest /absolute/approved-jobs.json` を利用する。承認待ちは依存する作業だけを停止し、独立レビューを継続する。人が用意したマニフェストの SHA-256 と一致しない入力は送信しない。

本POCは読み取り専用レビューだけ実行できる。実装の委譲や画像生成は有効化されていない。Claude Code の権限を上げず、deny フロアと人の承認点を維持する。APIキーへの切り替え、追加クレジットの購入、リトライの無限化、MCP経由の任意コマンド実行は禁止。

セットアップ、承認モデル、制約: [docs/factory/README.md](../../../docs/factory/README.md)
