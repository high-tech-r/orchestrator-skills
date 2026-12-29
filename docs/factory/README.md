# Software Factory — Phase 1 (experimental, opt-in)

Existing Orchestrator-skills stay authoritative; this extension can be invoked by Claude Code or Codex. Phase 1 is a read-only delegated-review adapter and a bounded review queue. It is not an autonomous implementation or production-deployment system yet.

## Requirements and observed environment

- WSL2/Linux, Python 3.10+, a trusted Codex CLI version supporting `exec --ignore-user-config --ephemeral --output-schema`, and a ChatGPT subscription login. No third-party Python dependencies.
- Use a separate trusted OS user/account for sensitive jobs. The subprocess sandbox is read-only but not a guarantee against all reads; never expose customer secrets or unapproved material to an agent. The snapshot directory is **not** a security sandbox.
- Disable paid additional usage/automatic credit purchasing in the account as appropriate. The wrapper strips API credentials and custom endpoint environment variables, checks login mode, uses the OpenAI provider and forces ChatGPT login, and neither retries nor falls back to a different provider. This does not control server-side billing, credits, managed settings, or the behavior of a compromised CLI.
- User config is disabled for review to avoid arbitrary user-configured MCP servers. A fresh temporary directory avoids repository-local instructions/MCP; the user's existing exec rules and managed restrictions remain in force. A permission/sandbox failure must be surfaced rather than bypassed.
- The development environment reported Codex CLI 0.172.0-alpha.2 and ChatGPT login. Live synthetic review did not complete successfully (CLI exit 1); WSL2 and Claude Code are unverified. No paid API was invoked. Built-in images via non-interactive CLI are not verified.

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
| Edit approved files in a feature worktree; commit on feature branch | Next phase; pre-approve scope after actual adapter isolation is implemented |
| Tier S design / S,A merge checkpoints | Human review remains as specified by existing Tier |
| New secret access, outbound data beyond scope, dependency changes outside approved scope, paid usage, push/merge/deploy | Human checkpoint; no unattended approval |
| Force push, self-granted permissions, forbidden operations | Keep current deny floor; never auto-approve |

Review all pending approval items together in the morning: task, risk, exact change, reason, evidence, dependency, next action. Display failures, not just successes. For nightly operation the runner is launched locally after the batch is agreed. No scheduling service is installed by this POC.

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

Jobs are ordered, at most 20; dependencies must point to earlier jobs. An unresolved predecessor defers dependent work, never unrelated work. Unknown actions fail before starting. Approval checkpoints, implementation and image jobs are deferred by the POC. A changed snapshot is blocked. A review pass is not an authorization for a subsequent external action. Exit 0 means all selected reviews returned advisory pass, 2 means follow-up needed, 1 means invalid launch. The caller controls report location and must protect it from accidental commit.

## Next phase: feature worktrees and single-writer orchestrator

```
repo main (protected; human merge)
  ├─ feat/F-101  -> ../worktrees/F-101 (Claude or Codex)
  ├─ feat/F-102  -> ../worktrees/F-102 (Claude or Codex)
  └─ feat/F-103  -> ../worktrees/F-103 (waiting for approval)
```

- One feature = one branch and Git worktree, based on a verified base SHA. Only the coordinator creates branches/worktrees after verifying the agreed scope, unique path and a clean base. No automatic merge, checkout of another agent's dirty branch, or deletion.
- Dependency DAG: independent low-risk features can progress while an S/A gate waits. Explicit shared-file locks and conflict detection prevent simultaneous edits to central manifests, shared code or build resources. Build/CI artifacts and secret-free receipts are tied to the exact commit SHA.
- Existing `.orchestrator/project_status.yaml` and `docs/backlog.html` have one writer: the coordinator. Worker progress is emitted as separate structured receipts; workers never update the global backlog, bypass a Tier gate, or treat an advisory pass as a gate pass. The present orchestrate Skill is feature-serial; opt-in parallel execution needs an explicit state model and compatibility migration before changing it.
- Each worker uses pre-agreed file/path and command scope, bounded runtime and retries, no arbitrary shell delegation. A safe implementation adapter requires real OS/write isolation, not just prompt instructions. Worktree alone does not isolate secrets, the shared .git object/ref store, dependencies or other OS resources.
- At gate checkpoints keep the worktree and checkpoint SHA, record why approval is required, and schedule another independent task. After approval, revalidate that exact SHA, rerun required tests and review changed base/diff before merge.
- The morning report should group approval decisions by feature, with diff and test evidence rather than a stream of routine subprocess approvals. This is a proposed next step; no worktree provisioning, implementation adapter, durable queue/resume or scheduled overnight execution is enabled here.

## Quality gates and acceptance

| ID | Requirement | Test evidence |
|---|---|---|
| R1 | ChatGPT login mandatory, fixed sandbox/provider, no key fallback | test_agent_bridge: auth/account/env tests |
| R2 | Invalid or failed results never become success | schema/timeout/CLI failure tests |
| R3 | Independent review continues if checkpoint/dependency is blocked | test_factory_queue: checkpoint/failure tests |
| R4 | Manifest is bounded, validated before execution and snapshot content pinned | manifest/hash/time budget tests |
| R5 | Image and implementation actions unavailable until verified | queue deferral tests |
| R6 | No changes to existing hooks, gates, or default pipeline | separate opt-in files and README link |

Design check: schema and adapter agree; no new dependencies; no existing authority is overridden. Integration status: unit tests passed; live CLI failed in development environment; user WSL2 acceptance still pending. Gate 3 remains optional/advisory. For the next phase, test a real snapshot on WSL2, verify a built-in imagegen can produce a real PNG through `codex exec` without paid fallback, and review the approval/worktree design before enabling writes. 
