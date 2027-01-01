---
name: factory-launch
description: Supervise approved feature workers using Claude Code or Codex CLI with bounded runtime, stop/resume receipts and no paid fallback.
---

# Worker Launcher

Read [launcher.md](../../../docs/factory/launcher.md) and the existing working agreement first.

- Operator approves exact tasks, execution scope, local feature commits, runtime, review limit, and provider. Never fabricate the two run confirmations or Gate 1 evidence.
- Separately isolated trusted execution environment and subscription-only billing configuration are prerequisites; Git worktrees alone do not isolate workers.
- Invoke factory_launcher.py run/status/stop from the trusted coordinator. Do not bypass hooks, broaden permissions, approve gates, use paid API, or substitute providers.
- Inspect private run receipts and scheduler report. Blocked/failed/timeout tasks preserve edits; resume only with explicit evidence of process termination and a clean approved checkpoint.
- Submitted is review pending. Independently verify actual tests and Gate 2, follow Tier rules and optional Gate 3. No automatic merge/push/deploy. No asset or 3D adapter added.

For WSL2 prefer --docker-config with an operator-approved immutable image, restricted network and dedicated provider volumes. Read [docker.md](../../../docs/factory/docker.md); run the account-free smoke test before any real worker. No Docker socket/host home/Git metadata mounts.

Nightly scheduling is opt-in after real Docker acceptance; see [nightly.md](../../../docs/factory/nightly.md). Operator arms explicit dates and scope, no automatic retry or permission changes. Check morning receipts without auto-accepting gates.

For an operator-requested transfer between Claude Code and Codex, use factory-bridge to summarize the checkpoint and outstanding gates. Only the operator may perform the documented handoff. Keep independent approved work moving while a provider is held. Never convert a denial, CLI error or usage limit into automatic fallback.
