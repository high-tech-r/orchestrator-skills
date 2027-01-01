# Software Factory — Phases 1–11 (experimental, opt-in)

> **はじめての方は [getting-started.md](getting-started.md)（日本語）へ。** 練習用のプロジェクトで、導入から結果の確認までを1本の手順で試せます。
> New here? Start with [getting-started.md](getting-started.md) (Japanese). This page is the reference.

Existing Orchestrator-skills stay authoritative; this extension can be invoked by Claude Code or Codex. Phase 1 is a read-only delegated-review adapter and a bounded review queue. Phase 2 adds real feature worktree provisioning, a durable dependency/approval coordinator and a mechanical PCM WAV validation gate. Phase 3 adds a bounded, opt-in CLI worker supervisor for trusted, separately isolated execution. Real workers have been run only with the Docker backend (see [live-verification.md](live-verification.md)). No production deployment.

## Optional module selection

[Module Manager](modules.md) supports selective private installation of Phases 1–11, dependency resolution, bundle verification and a shared CLI/config format for the optional local Control Center. Legacy script entrypoints stay compatible; installing a module does not activate it or authorize any external action.

## Requirements and observed environment

- WSL2/Linux, Python 3.10+, a trusted Codex CLI version supporting `exec --ignore-user-config --ephemeral --output-schema`, and a ChatGPT subscription login. No third-party Python dependencies.
- Use a separate trusted OS user/account for sensitive jobs. The subprocess sandbox is read-only but not a guarantee against all reads; never expose customer secrets or unapproved material to an agent. The snapshot directory is **not** a security sandbox.
- Disable paid additional usage/automatic credit purchasing in the account as appropriate. The wrapper strips API credentials and custom endpoint environment variables, checks login mode, uses the OpenAI provider and forces ChatGPT login, and neither retries nor falls back to a different provider. This does not control server-side billing, credits, managed settings, or the behavior of a compromised CLI.
- User config is disabled for review to avoid arbitrary user-configured MCP servers. A fresh temporary directory avoids repository-local instructions/MCP; the user's existing exec rules and managed restrictions remain in force. A permission/sandbox failure must be surfaced rather than bypassed.
- WSL2 with Codex CLI 0.180.0 and ChatGPT login returned structured findings and a separate advisory pass on synthetic inputs. A third review failed for an undetermined reason. Built-in images remain unverified.

Official references (2026-12-29): [non-interactive](https://learn.chatgpt.com/docs/non-interactive-mode), [authentication](https://learn.chatgpt.com/docs/auth), [image generation](https://learn.chatgpt.com/docs/image-generation), [Claude -p](https://code.claude.com/docs/en/headless).

## Single review

After the operator has approved the exact data, prepare an external review snapshot with no secrets. Include enough context for reproducible findings. Do not automatically submit the complete repository.

```bash
codex login status
python3 -m unittest discover -s tests -v
python3 scripts/agent_bridge.py review --input /absolute/approved-snapshot.txt --timeout 180
```

Exit 0 means a schema-valid advisory review result was obtained, not that the code passed its gates. Exit 1 is blocked/failed/timed_out. No auto-retry; no fallback to API or another provider. The output is JSON with provider, billing policy, status, detail, review; review contains verdict, summary, findings (severity/location/problem/suggestion). The agent must verify findings independently and record results under the existing gate workflow.

## Approval fatigue and overnight batches

Avoid per-tool blanket approval and "allow all". Agree once per work batch on **purpose, data scope, permitted actions, branch/working tree, maximum runtime and stopping points**. The operator prepares and retains the manifest outside the writable agent workspace. A manifest is not cryptographically signed authorization; do not treat an agent-generated manifest as human consent. For enforcement in a hostile repository, run with separate principals / permissions and a user-owned policy service.

| Action | Default treatment |
|---|---|
| Read approved files; run tests/lints using pre-agreed fixed commands | Eligible for pre-approval in isolated environment (test runners can execute arbitrary project code; isolation is needed) |
| External review of exact approved snapshot | Run using this POC; one batch approval, no per-command UI prompts |
| Generate assets using built-in ChatGPT | Defer until verified, approve references and budget/allowance up front |
| Edit approved files in a feature worktree; commit on feature branch | Worktree scheduling and bounded launcher implemented; operator-provided isolation and real CLI acceptance required |
| Tier S design / S,A merge checkpoints | Human review remains as specified by existing Tier |
| New secret access, outbound data beyond scope, dependency changes outside approved scope, paid usage, push/merge/deploy | Human checkpoint; no unattended approval |
| Force push, self-granted permissions, forbidden operations | Keep current deny floor; never auto-approve |

Review all pending approval items together in the morning: task, risk, exact change, reason, evidence, dependency, next action. Display failures, not just successes. Nightly operation is opt-in after a time-limited approval and Docker acceptance. No scheduling service is installed by this POC.

Example manifest (real absolute path and SHA-256 required; get hash with `sha256sum /absolute/review.txt`):

```json
{
  "jobs": [
    {"id": "F-001-approval", "kind": "human_checkpoint", "depends_on": [], "reason": "Tier A merge approval"},
    {"id": "F-002-review", "kind": "review", "depends_on": [], "input": "/absolute/review.txt", "sha256": "<64 lowercase hex characters>"}
  ]
}
```

```bash
python3 scripts/factory_queue.py --manifest /absolute/approved-jobs.json --timeout 180 --batch-seconds 900 > /absolute/batch-report.json
```

Jobs are ordered, at most 20; dependencies must point to earlier jobs. An unresolved predecessor defers dependent work, never unrelated work. Unknown actions fail before starting. Approval checkpoints, implementation, image and audio jobs are deferred by the review batch. A changed snapshot is blocked. A review pass is not an authorization for a subsequent external action. Exit 0 means all selected reviews returned advisory pass, 2 means follow-up needed, 1 means invalid launch. The caller controls report location and must protect it from accidental commit.

## Feature worktrees and single-writer orchestrator

The Phase 2 coordinator implements feature branch allocation, private durable state, dependency and parallel limit checks, scoped path/resource conflicts, Tier approval checkpoints, leased worker receipts and exact committed-diff verification. It never launches workers or merges to main. See [worktree scheduler setup, acceptance matrix and examples](worktrees.md).

## Worker Launcher

Phase 3 starts/monitors/stops native Claude Code and Codex CLI processes, preserves workspace edits and submits scoped local checkpoints for review. Provider failures hold further starts for that provider; independent tasks continue. See [launcher setup, stop/resume and limitations](launcher.md). No automatic approval or provider fallback.

## Docker execution backend

Phase 4 adds an optional Docker backend for WSL2: isolated tracked-file snapshots, dedicated provider account volumes, fixed container limits, actual container stop, and scoped import after confirmed exit. See [Docker setup and smoke test](docker.md). On WSL2, real Codex and Claude workers completed practice tasks, also in parallel, and Codex completed tasks in a real project.

## Nightly operation and morning reports

Phase 5 adds a bounded, operator-armed nightly scheduler, duplicate protection, pause, provider holds across approved nights, private morning Markdown/JSON reports and optional WSL2 user-systemd timer templates. See [nightly operation](nightly.md). Batches started by hand and one started by cron were tested; the systemd timer, runs of several hours and an exhausted allowance were not.

## Multimedia assets

Phase 6 implements a private subscription asset request/ingest/review/publish queue for images, original BGM, sound effects, ambience and synthetic narration. Static PNG and existing PCM WAV mechanical checks are separate from visual/listening review. Explicit asset features wait until approved files are submitted, and independent code tasks continue. See [asset pipeline](assets.md) and [audio checks](audio.md). Actual generation/download remains operator-mediated; unverified headless paths and paid API fallback are disabled.

## Release Manager

Phase 7 adds an opt-in private, operator-approved release ledger and Codemagic v3 adapter for TestFlight / Google Play internal builds. Exact tag, workflow digest, version reservation, durable dispatch, status/cancel, separate real device QA and human production promotion handoff. No worker release credentials, automatic deployment, new store API or scheduled execution. See [release setup and acceptance](release.md). Live provider/store acceptance remains pending.

## Deployment Manager

Phase 8 adds independent GitHub Actions staging dispatch, exact tag/workflow/image pins, durable run monitoring, explicit health receipts, and a trusted single-service Docker Compose staging adapter with verified rollback. Production remains an operator-approved same-artifact manual handoff. On-premise/cloud share the same transport; no infrastructure changes. See [deployment setup](deployment.md).

## Infrastructure Manager

Phase 9 adds a standalone staging-only IaC ledger: Terraform/OpenTofu saved-plan inspection, exact digest approval, guarded apply, and separate infrastructure verification; Ansible syntax/check/diff only. Cloudflare starter creates a test tunnel with a 404 catch-all, not DNS or production routing. See [infrastructure setup](infrastructure.md). No provider execution during installation, automatic rollback, or production apply. Live acceptance remains pending.

## Operations Manager

Phase 10 adds independent read-only UptimeRobot v3 polling, normalized operator-supplied application-log/dependency/security observations, incident deduplication, stale/unknown handling and unapproved repair candidates. Existing monitoring stays authoritative; no monitor mutation, live AI diagnosis, GitHub issue creation or automatic remediation. See [operations setup](operations.md). Live provider and timer acceptance pending.

## Control Center

Phase 11 adds an independent Japanese local Web dashboard, authenticated read-only projections of operator-selected state files, and module configuration planning/download with the existing resolver. No approval, installation or execution endpoint. See [Control Center setup](control-center.md).

## Quality gates and acceptance

| ID | Requirement | Test evidence |
|---|---|---|
| R1 | ChatGPT login mandatory, fixed sandbox/provider, no key fallback | test_agent_bridge: auth/account/env tests |
| R2 | Invalid or failed results never become success | schema/timeout/CLI failure tests |
| R3 | Independent review continues if checkpoint/dependency is blocked | test_factory_queue: checkpoint/failure tests |
| R4 | Manifest is bounded, validated before execution and snapshot content pinned | manifest/hash/time budget tests |
| R5 | Review queue defers generation and implementation; dedicated adapters remain opt-in | queue deferral tests |
| R6 | No changes to existing hooks, gates, or default pipeline | separate opt-in files and README link |

Gate 3 remains optional and advisory. Results and outstanding tests: [live-verification.md](live-verification.md) and [phase12.md](phase12.md), in the full repository. Each installation still needs its own acceptance before unattended writes.
