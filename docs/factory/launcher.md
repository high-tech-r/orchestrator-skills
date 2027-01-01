# Phase 3 — Worker Launcher (experimental, opt-in)

The launcher connects the Phase 2 coordinator to native CLI workers. It is a
foreground, bounded supervisor, not a background daemon, installer, OS sandbox
or permission broker. It can run multiple independent features and save
reviewable commits on their feature branches. No automatic approval, merging,
pushing, deployment, paid fallback, provider substitution or asset generation.

## Before enabling real unattended writes

For WSL2, prefer the optional [Docker backend](docker.md). It keeps host Git/state outside the worker and uses a disposable tracked-file snapshot. Actual Docker runtime acceptance is separately required. The instructions below describe the native backend unless Docker configuration is passed.

1. Use a **disposable, dedicated Linux/WSL2 execution environment** (prefer a
   separate VM with no sensitive host mounts, SSH agents, production access or
   customer data). Worktrees and Unix mode 0700 are not isolation from agents
   sharing the same UID; this POC does not implement an isolation boundary or
   protect coordinator state from a hostile worker. Do not use on untrusted
   repositories or normal development machines holding unrelated credentials.
   Keep the trusted launcher source, plan, state and logs under operator control;
   use stronger OS separation before hostile workloads and restrict egress.
   A process group is not a cgroup; detached processes can escape it.
2. Install trusted CLI versions and sign into Claude Code with the Claude
   subscription, Codex using ChatGPT. Turn off paid extra usage / credit
   auto-purchases where available; verify actual organization/account billing
   policy. Review effective user, repository and managed configuration, hooks,
   MCP servers, tool credentials and provider routing. Do not configure API
   keys, custom billing gateways, or arbitrary external tool access. The wrapper
   filters inherited environmental credentials, but cannot control a provider's
   server-side billing or arbitrary on-disk settings. No fallback is attempted.
3. Retain the existing working agreement, deny floor and Tier rules. Approve the
   exact feature plan and source scopes, test execution, runtime limits and
   **coordinator commits on feature branches**. The worker must not change Git
   refs/index. Codex uses workspace-write (network disabled for shell commands,
   no escalation prompts); this must be explicitly allowed by the working
   agreement. Do not run if a stricter permission posture applies. Claude uses
   the existing effective permission mode and hooks; does not enable auto or
   permissive mode itself. Permission failures are not automatically approved.
   Codex ignores user config for provider/MCP hygiene; managed rules and project
   config still matter. Do not use this adapter if ignoring user config would
   remove a stricter local rule. The operator's confirmations are attestations,
   not automatic security verification.
4. Use a fresh private scheduler root on the Linux filesystem, initialized with
   the [worktree manifest](worktrees.md). Only the launcher/operator may claim,
   resume, block, submit or accept. Do not run other scheduler mutation commands
   while the supervisor is active. Tier S design approval must already exist
   before the task is claimed. Existing requirements/Gate 1 evidence is required.

## Approved launcher plan

One JSON file outside the worker checkout, prepared by the operator. Base,
provider, paths and Gate 1 evidence must match the scheduler manifest exactly;
repinning requires reapproval. Example (replace the SHA and paths with the
actual already-approved values):

```json
{
  "batch_seconds": 18000,
  "worker_seconds": 1800,
  "max_starts": 6,
  "max_pending_reviews": 3,
  "tasks": {
    "F-101": {
      "base": "<actual full commit SHA>",
      "provider": "claude",
      "paths": ["app/lib/game"],
      "gate1_evidence": "docs/consistency_report/F-101_gate1.md",
      "instruction": "Implement the Gate 1 approved feature and run the agreed local tests.",
      "resume_evidence": null
    },
    "F-102": {
      "base": "<actual full commit SHA>",
      "provider": "codex",
      "paths": ["scripts/art"],
      "gate1_evidence": "docs/consistency_report/F-102_gate1.md",
      "instruction": "Implement the approved changes and verify the actual behavior.",
      "resume_evidence": null
    }
  }
}
```

Limit 12 hours per batch, 1 hour per worker, up to 50 starts, scheduler parallel
cap, and at most 1–3 reserved pending review slots (submitted + running +
provisioning). Set the review cap no higher than the project's actual
working-agreement limit. No automatic retry within a batch. Time limits are
supervisor polling limits, not a precise hard real-time bound; auth, Git,
process shutdown and OS scheduling may add latency.

```bash
ROOT="$HOME/factory-sample"
python3 scripts/factory_launcher.py --root "$ROOT" run \
  --plan /absolute/approved-launch.json \
  --isolated-environment-confirmed --subscription-only-confirmed
```

Run in a persistent WSL session (e.g. tmux) after manual acceptance. Both flags
are mandatory; neither creates isolation or disables paid usage by itself.
The first JSON output contains the run ID and report path. From another shell:

```bash
python3 scripts/factory_launcher.py --root "$ROOT" status --run-id "$RUN_ID"
python3 scripts/factory_launcher.py --root "$ROOT" stop --run-id "$RUN_ID" --task F-101
# Or request stop of all workers / no further launches:
python3 scripts/factory_launcher.py --root "$ROOT" stop --run-id "$RUN_ID"
python3 scripts/factory_scheduler.py --root "$ROOT" report
```

A stop is a request, not confirmation of termination. It is observed on the
supervisor's next polling cycle. Closing the terminal (SIGHUP) or a plain kill
(SIGTERM) of the supervisor works like a stop of all workers; the report then says `interrupted`, and a
nightly schedule waits for you to re-arm it. The supervisor signals its own live process
group (TERM then KILL if still present), waits for the leader, and preserves
dirty edits. Never signal a PID from a stale report. An abrupt supervisor
SIGKILL, machine shutdown, escaped subprocess, or failed termination requires
operator reconciliation; the next batch refuses to start with existing running
or provisioning leases. Inspect processes/VM and actual Git state before using
scheduler block/resume. Do not clear locks or kill arbitrary PIDs automatically.

## Lifecycle and receipts

- Read plan and readiness; skip Tier approval, dependency, conflicting path and
  resource waits. Auth check before claim; only ChatGPT login for Codex and
  Claude.ai first-party login for Claude are accepted. A missing CLI or
  unconfirmed login holds that provider, not the other provider.
- Claim a leased worktree and launch a fixed CLI command with a bounded prompt.
  Claude uses print JSON, max 30 turns, structured output; Codex uses exec with
  schema and fixed workspace-write sandbox. No shell interpolation, arbitrary
  CLI arguments, forced hook trust, auto-upgrade of permission mode or escalation.
- Monitor process, time, stop markers and log size (4 MiB per stream, checked by
  polling; not a hard quota). Nonzero CLI exit holds new starts for that provider
  for this batch; already-running tasks finish or hit their own limits. Exception:
  Claude reaching its turn limit ends only that task (`turn_limit`). A worker
  can report provider_unavailable or blocked. No guessing quota-reset times.
- Only schema-valid ready result with successful CLI execution is eligible for
  checkpoint. Any Claude permission denial, even one the worker recovered from, or a
  missing denial receipt blocks the task (`permission_denied`).
  Coordinator verifies unchanged branch/HEAD/index, allowed tracked/untracked
  regular paths; stages exact paths and commits. Native workers: with the existing
  Git hooks. Docker workers: without them (see docker.md). It then
  validates full base-to-HEAD diff and clean worktree via scheduler submit.
  No ignored files are staged; ignored effects, other files and commands outside
  the worktree are not audited here. A rejected result or dirty checkpoint is
  preserved for manual inspection, never reset. Local commit is not a quality
  gate pass. Test/implementation statements are untrusted worker claims.
- Submitted means *review pending*. Independently verify actual tests and Gate 2
  against the submitted SHA, follow the existing human/Tier/Gate 3 policy and
  call scheduler accept only with genuine evidence. Dependencies still need an
  explicitly repinned integrated base; no automatic merge or rebase. The review
  cap is conservative even for lower tiers until acceptance.
- Resume is a **new CLI session from a verified Git checkpoint**, not vendor
  conversation replay. After confirming old processes stopped, inspect and
  commit approved dirty changes if any under the working agreement. Set
  resume_evidence on that blocked task in a new operator-approved plan; leave
  other fields unchanged. The scheduler grants a fresh lease and rechecks
  readiness. No automatic crash recovery or blind retry.

Run reports contain task statuses and provider holds, not raw CLI content or
credentials. Private per-task stdout/stderr, schema and (Codex) result files
live in ROOT/runs/RUN_ID. TASK-errors.txt there and the block reason state why a
start or result was refused. They may contain sensitive project details; do not
commit or publish them. The report is replaced atomically. Exit 0 means all
selected tasks submitted, 2 means incomplete/review or intervention needed,
1 means invalid launch/failure; Ctrl-C returns 130. Submissions always need
separate gate review.

## Verification and limitations

Tests use real temporary Git repositories and fake CLI subprocesses: independent
progress, login failure, provider hold, timeout, stop, resume, disallowed paths,
Tier S, max review reservations, exclusive supervisor, plan drift, structured
receipts. With the Docker backend, real Codex and Claude workers have completed
tasks on WSL2 (see [live-verification.md](live-verification.md)). Native workers,
without Docker, are **not yet verified** for writes. First do a harmless one-feature smoke test with each
provider in a disposable environment, then two independent features; verify
actual billing, permission deny, clean scope, stopping, output and Gate 2.
Nightly scheduling/boot persistence and integration with the central backlog
remain follow-up work. Unity/Godot/Blender and other adapters are not added.

References: [Claude CLI](https://code.claude.com/docs/en/cli-reference),
[Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode),
[Codex configuration](https://learn.chatgpt.com/docs/config-file/config-reference).

For time-bounded unattended operation use [nightly.md](nightly.md) with Docker live acceptance. The nightly scheduler shares the launcher lock, checks absolute window cutoff, and supplies morning receipts. Timer templates are not automatically installed.

## Claude Code と Codex の連携

既存プロジェクトでは専用の検証ブランチと、プロジェクト外の個人専用ディレクトリを使う。以下は WSL2 でフレームワークのルートから実行する。PROJECT は信頼済みの検証用 checkout の絶対パス。設定の変更は不要。既存の同名 Skill、シンボリックリンク、共有ディレクトリには上書きしない。

```bash
set -eu
umask 077
: "${PROJECT:?set PROJECT to a dedicated checkout}"
PRIVATE="$(mktemp -d "$HOME/factory-integration.XXXXXXXX")"
export FACTORY_HOME="$PRIVATE/runtime"
python3 -B scripts/factory_modules.py configure --profile nightly --output "$PRIVATE/modules.yaml"
python3 -B scripts/factory_modules.py install --config "$PRIVATE/modules.yaml" --bundle "$FACTORY_HOME"
python3 -B scripts/factory_modules.py verify --bundle "$FACTORY_HOME"
for parent in .claude .agents; do
  test ! -L "$PROJECT/$parent"
  test ! -L "$PROJECT/$parent/skills"
  dest="$PROJECT/$parent/skills/factory-bridge"
  test ! -e "$dest" && test ! -L "$dest" || exit 1
done
for parent in .claude .agents; do
  mkdir -p "$PROJECT/$parent/skills"
  dest="$PROJECT/$parent/skills/factory-bridge"
  mkdir "$dest"
  cp .claude/skills/factory-bridge/SKILL.md "$dest/"
done
```

両 CLI を検証ブランチで開き直し、Claude Code では /factory-bridge、Codex では $factory-bridge で進捗や引継ぎ候補を確認する。外部バンドルのパスと非公開状態 ROOT は信頼された運用端末だけで指定する。nightly プロファイルは必要な CLI を配置するだけで予約も実行もしない。追加したファイルは未追跡になる。実際のスケジューラー初期化にはクリーンな checkout が必要。既存の手順に従い承認済みコミットを使うか、別のクリーンな checkout を指定する。

既存の CLAUDE.md、Skills、MCP、フックは元の端末上でそのまま利用する。プロバイダー間で認証情報や MCP 設定を複製しない。プロジェクト内に MCP 設定や秘密がある場合はスナップショット送信の前に内容と実行権限を確認し、未承認の情報があれば停止する。設定変更が別途必要な場合は、事前にオペレーターがアクセス制限した保管先へバックアップする。

取り消すときは追加した2つの SKILL.md を元のファイルと cmp で照合し、一致する場合だけ追加ディレクトリをそれぞれ PRIVATE 配下の別名に退避する。変更があれば差分を保全する。FACTORY_HOME を解除し、実行中のバンドルや既存設定を削除しない。

### 運用者による handoff

1. 利用枠の状況を運用者が確認する。課金、権限拒否、障害を自動判別して迂回しない。夜間は独立した承認済みタスクを続行し、保留分を朝にまとめる。担当変更前に予約を pause し、プロセス・コンテナの停止とリースの解消を確認する。
2. 運用者が元計画と変更計画を非公開で管理する。対象の provider だけを claude から codex または逆方向に変更する。blocked では停止と作業点を確認した resume_evidence も必要。未取込の Docker 作業や未コミットの変更は自動転送しない。pending は基点、blocked は検証済み worktree の HEAD を使う。
3. 受け手への送信範囲、対象 SHA、作業指示、費用、隔離、レビュー条件が承認内にあることを確認する。下記は運用者専用。証跡は非機密の参照 ID を使う。確認フラグは本人認証や署名の代替にならない。実行者と状態ファイルへのアクセスを OS 側で制限する。

```bash
python3 -B "$FACTORY_HOME/scripts/factory_launcher.py" --root "$ROOT" handoff \
  --prior-plan "$OLD_PLAN" --plan "$NEW_PLAN" --task "$TASK" \
  --head "$APPROVED_SHA" --evidence "$APPROVAL_REF" --human-confirmation
```

4. report で担当、状態、履歴を確認する。handoff は起動や承認を行わない。実行時に同じ変更計画を指定し、通常の run の条件を満たすこと。既存の予約は流用せず、受入済みの運用者が再設定する。blocked の夜間再開は禁止。担当を戻す場合も同じ検証と承認が必要。
