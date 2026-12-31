---
name: factory-bridge
description: Claude Code と Codex の担当変更の準備、承認待ちの整理、Software Factory の進捗確認。運用者の明示依頼時のみ使用。
---

# 共同作業の手順

1. プロジェクトの CLAUDE.md、AGENTS.md、作業合意、既存の orchestrate / design / implement / test-design / consistency-check / review-guide の該当手順を確認する。既存の権限、deny、MCP 許可範囲、Tier と Gate を維持する。
2. 信頼された運用端末のみで、運用者指定の外部バンドル FACTORY_HOME と非公開の ROOT を使う。作業ワーカーに状態ファイルや認証情報を渡さない。指定がなければパスを推測しない。
3. 運用端末での確認は `python3 -B "$FACTORY_HOME/scripts/factory_scheduler.py" --root "$ROOT" report` を使う。未承認タスクは保留し、独立した承認済みタスクを既存の計画内で継続する。夜間の再試行、再開、予約の有効化は禁止。
4. 利用枠不足時は担当変更の候補をまとめる。対象 ID、元と先の AI、基点と現在の SHA、許可パス、テスト結果、未解決事項、停止確認、送信範囲を示す。拒否や認証失敗を利用枠不足と推測しない。会話ログ・秘密・MCP 設定を転送しない。
5. 担当変更は運用者が docs/factory/launcher.md の handoff 手順で行う。AI は承認証跡の発行、確認フラグの代行、担当の自動変更をしない。権限拒否の迂回、課金 API、追加利用は禁止。実行・再開は別の承認済み操作とする。
6. 提出はレビュー待ち。独立検証の結果を既存の品質ゲートで確認し、自己承認・自動マージ・本番反映をしない。
