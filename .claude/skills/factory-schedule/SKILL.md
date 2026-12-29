---
name: factory-schedule
description: Opt-in coordinator for independent feature worktrees, bounded claims, approval checkpoints, and durable status. Use only with an operator-approved manifest and existing Gate 1 evidence.
---

# 機能別worktree・承認待ちのスケジューリング

- 既存の Tier / Gate / 作業合意を維持する。並列実行はオプトイン。単一コーディネーターだけが全体進捗・backlogを更新する。
- 人が選んだ基点SHA、機能ID、Tier、Gate 1証跡、依存、対象ファイル、共有リソース、担当AI、同時実行数をマニフェストに記録する。自己承認禁止。
- `scripts/factory_scheduler.py` の init / report / claim で状態を作り、実行可能な機能だけを割り当てる。作業者自身に新規ブランチ選択・全体状態変更・承認操作を委任しない。
- 起動・監視・停止には Phase 3 の Worker Launcher を利用できる。工場のリースはコーディネーターが保持し、合意済みの実行計画と別途用意した隔離環境を必須とする。
- submit で基点との差分・クリーンな作業ツリー・ブランチ・SHA・対象外ファイルを確認する。Gate 2等の実証結果は別途照合し、accept で記録する。Tier S/A は人の確認が必須。
- block で利用枠切れ・承認待ち等の理由を保存し、独立機能を継続する。resume は前の作業者が停止しクリーンなチェックポイントが確認できた場合だけ再リースする。
- 他機能の成果が基点に入っていない依存タスクは開始しない。合意した新しい基点への repin とGate 1再確認が必要。リスクや権限の拡大・費用変更・マージは人へ。
- report をまとめて確認し、夜間実行は隔離環境での実CLI受入試験後に行う。cron化は未実装。

詳細・コマンド例: [worktrees.md](../../../docs/factory/worktrees.md) / [launcher.md](../../../docs/factory/launcher.md)
