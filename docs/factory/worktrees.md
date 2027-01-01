# Phase 2 — Feature worktrees and durable scheduling

## Implemented scope

An opt-in local coordinator provisions a worktree from an operator-approved full commit SHA per feature; the single-writer state is outside the original checkout and every feature checkout. Git worktree does not isolate the shared .git store, secrets, dependency caches, hooks or OS resources. Only trusted code/repositories and an operator-controlled launcher may use this POC. It does not spawn coding workers, merge, push, delete worktrees, alter Git hooks, or implement OS-level isolation. It does not modify the old serial orchestrate Skill or its state.

## Setup

Use one factory root per repository and a trusted, clean coordinator checkout. Root must be a **new** absolute canonical directory, disjoint from checkout and Git metadata; choose a parent that exists on the WSL Linux filesystem, not a mount without reliable flock semantics. It is created with mode 0700. A malicious process of the same UID can still modify state; separate OS principals and stronger sandboxing are required before untrusted overnight writes.

The operator prepares an immutable-in-practice approved manifest (not generated as its own approval by a worker), with full base SHA from the actual repository. Each feature already has Gate 1 evidence; Tier S also needs human design approval. Example:

```json
{
  "max_parallel": 2,
  "tasks": [
    {
      "id": "F-101",
      "base": "<actual full commit SHA>",
      "tier": "A",
      "provider": "claude",
      "depends_on": [],
      "paths": ["app/lib/game"],
      "resources": ["android-build-copy"],
      "gate1_evidence": "docs/consistency_report/F-101_gate1.md"
    },
    {
      "id": "F-102",
      "base": "<actual full commit SHA>",
      "tier": "B",
      "provider": "codex",
      "depends_on": [],
      "paths": ["scripts/art"],
      "resources": [],
      "gate1_evidence": "docs/consistency_report/F-102_gate1.md"
    }
  ]
}
```

Paths are case-sensitive literal repository-relative paths or directory prefixes, not globs. Locks compare path prefixes case-insensitively. Resources are explicit lock names (e.g. the single shared Windows Android build copy). Shared dependency/lock files or build resources need declared overlapping path/resource locks. Sensitive paths, central state, permission settings and workflows are excluded from this POC's committed-change scope; use a separately approved workflow for such modifications. Manifest order is the stable scheduling priority; dependencies point to earlier IDs. Max 50 tasks, parallel cap 1–8, per-command Git timeout 60s.

```bash
ROOT="$HOME/factory-sample"
REPO="$HOME/projects/sample-app"
python3 scripts/factory_scheduler.py --root "$ROOT" init --repo "$REPO" --manifest /absolute/approved-features.json
python3 scripts/factory_scheduler.py --root "$ROOT" report
python3 scripts/factory_scheduler.py --root "$ROOT" claim
# Optionally claim another independent task, if below max_parallel.
python3 scripts/factory_scheduler.py --root "$ROOT" claim
```

A claim prints the selected worktree, branch `factory/F-101`, approved paths, pinned base, provider, and unique lease. Launch the designated worker **only** with its approved scope, after verifying its local account and sandbox. Do not pass the private coordinator state or ability to approve/merge to a worker. This CLI is called by the trusted coordinator, not by arbitrary agent-generated commands. Returned lease is a stale-worker correlation value, not human authorization or a credential suitable for hostile actors.

## State machine

- pending -> provisioning (atomic intent before Git operations) -> running (successful checkout only).
- Tier S stays pending until `approve-design --task F-101 --evidence "<human evidence>"`. Independent tasks can be claimed while approval waits.
- Conflicting paths/resources stay pending while an earlier claim is running, blocked, submitted, provisioning or failed during provisioning. Slots count running/provisioning; blocked/submitted work retains conflict locks but does not consume a worker slot.
- If the worker pauses, after it stops, `block` records the reason and releases the runtime slot. `resume` requires an explicit operator confirmation that the old worker stopped, checks the existing branch and clean checkpoint, and issues a new lease. Dirty work is preserved; no reset/cleanup.
- Worker returns a commit SHA and evidence. Coordinator runs submit with lease and SHA; adapter checks attached worktree, base ancestry, branch, clean status, exact HEAD, committed diff paths, and rejects symlink/submodule edits. Renamed files are checked at both paths. This is after-the-fact validation, not preventive file isolation. Ignored files and out-of-worktree effects are not audited.
- Submit -> submitted (review pending); existing Gate 2 and appropriate review evidence must be checked against that SHA by the coordinator. `accept` records the evidence and rechecks the exact HEAD/diff. Tier S/A require explicit human confirmation; lower tiers follow existing working agreement. Accept is **not merge**, not a substitute for existing Gate 2 or a cryptographic proof of human approval.
- Dependencies need accepted predecessor SHA **in their base history**. Tasks whose approved scope overlaps an accepted feature also need its commit in their base history to avoid stale competing work. This POC intentionally does not infer squash/semantic equivalence. If an operator has a suitable integrated base, re-review Gate 1 and explicitly repin the still-pending task; Tier S approval resets. No automatic rebase/merge.
- A dirty coordinator checkout refuses the claim and leaves the task pending. A crash after provisioning intent or a Git failure leaves provisioning/provision_failed. After inspecting, the operator removes a leftover branch or worktree and runs `reset-provision --task F-101 --evidence "..."`; it refuses while anything is left. No automatic adoption/deletion of unknown branches. Never release a live/uncertain worker just because a timeout expired.

Commands after selecting a lease and worktree:

```bash
# Only the coordinator or authorized operator executes these commands.
python3 scripts/factory_scheduler.py --root "$ROOT" submit --task F-101 --lease "$LEASE" --head "$HEAD" --evidence "worker test report at HEAD"
python3 scripts/factory_scheduler.py --root "$ROOT" accept --task F-101 --evidence "Gate 2 and required review checked at HEAD" --human-confirmation
python3 scripts/factory_scheduler.py --root "$ROOT" block --task F-102 --lease "$OTHER_LEASE" --reason "subscription allowance reached; worker stopped"
python3 scripts/factory_scheduler.py --root "$ROOT" resume --task F-102 --evidence "operator confirmed old worker stopped and inspected checkpoint"
python3 scripts/factory_scheduler.py --root "$ROOT" repin --task F-103 --base "$NEW_BASE" --evidence "Gate 1 rechecked against new base"
python3 scripts/factory_scheduler.py --root "$ROOT" report
```

## Nightly orchestration roadmap

The report is a morning triage feed: feature, provider, tier, approved base, dependencies, worktree, status, readiness/lock reason, submitted SHA, worker evidence, approval and event history. No lease is printed by report. One long-running coordinator can claim independent work without re-approving routine steps; the operator must approve the batch externally once. The Phase 3 [Worker Launcher](launcher.md) now supervises bounded native CLI processes, checks subscription login and validates scoped checkpoints. It requires separate operator-provided isolation and does not switch providers automatically. It must never call approve-design or human-confirmation on behalf of a worker. Process monitoring is implemented in the launcher; scheduled execution, automatic crash recovery, OS isolation and central backlog synchronization are not implemented. The existing review adapter and batch remain available, as do the original serial Skills. 

## Acceptance matrix

| ID | Expected observable behavior | Verification |
|---|---|---|
| W1 | Distinct real worktrees, original main unchanged, no accidental overwrite | temporary actual Git repo tests |
| W2 | Tier S blocks before claim; Tier A/S human approval before accept; disjoint tasks continue | approval tests |
| W3 | Parallel cap, path prefix/resource collision and pending dependencies enforced | scheduler tests |
| W4 | Dependent base must contain accepted SHA; repin explicitly revalidates Gate 1 | dependency tests |
| W5 | Durable intent, no adoption on crash/collision, no stale worker lease | crash/collision/lease tests |
| W6 | Scope, committed SHA, branch/head, clean tree and symlink/submodule change validation | rejection tests |
| W7 | No merge/push, no global backlog changes, no worker launch; no security-boundary overclaim | source inspection and tests |

All integration tests use throwaway local Git repositories and never require account login, network or API fees.

Phase 6 supports explicit kind=asset/provider=chatgpt feature entries. Normal claim/resume and coding plans exclude those tasks; the dedicated asset publisher claims after review of approved bytes. Dependencies and existing Gate/Tier rules still apply. See [assets.md](assets.md).
