# Repository guidance for Codex

- Read `CLAUDE.md` for the shared lifecycle, honesty principle, quality gates and working agreement. Existing project rules and user-approved authority remain authoritative.
- Preserve Claude Code's existing permission posture and deny floor. Do not modify security settings to make delegation easier.
- Factory integration is opt-in. See `docs/factory/README.md`; use explicitly approved snapshots only. A review result is not a gate approval.
- Do not use API credentials, paid overage, alternative providers, automatic merging, or production deployment for the Factory POC.
- Feature scheduling is opt-in: read `docs/factory/worktrees.md` and use a private single-writer coordinator state. Workers cannot self-approve or merge. Worktrees are not OS isolation. The asset queue can generate, check and import images, sound and 3D models with operator-approved generators.
- For the Python POC run `python3 -m unittest discover -s tests -v` (stdlib only). Do not claim live WSL/Claude/image generation validation on the basis of test doubles.

- Worker Launcher: read `docs/factory/launcher.md`. Require operator-approved task plan, separately isolated trusted execution and disabled paid usage. Never auto-approve or retry, override a stricter posture, or treat CLI success as Gate 2. No real WSL integration is claimed without acceptance testing.

- For WSL2 prefer the opt-in Docker backend described in docs/factory/docker.md. Never expose the host checkout, Docker socket or host auth to workers. Verify actual Docker smoke and per-provider live acceptance before nightly scheduling; Docker alone is not an egress firewall.

- Nightly operation: read docs/factory/nightly.md. Only human/operator arming after real Docker acceptance is allowed. Do not install/enable timers, invent receipts, automatically resume failed jobs or treat report/submission as Gate 2.

- Multimedia: read docs/factory/assets.md. Use only the generators and limits approved in the asset manifest; paid APIs need explicit approval and a credit total. No fallback, purchases, overwrites or automatic merge. Files need the mechanical checks and exact SHA publication; an asset that no person has seen must say so, and a person judges look, sound, shape and rights before merging. Existing Gate 2 applies.

- Release Manager: read docs/factory/release.md. Separate operator-owned release runner and credentials, exact approved protected tag/workflow and internal-only Codemagic dispatch. No production APIs, automatic promotion, worker approval, or live dispatch without explicit operator authorization. Build completion is not store distribution.

- Module Manager: docs/factory/modules.md. Selection is opt-in, fixed trusted catalog, side-by-side private bundles, no worker or release authority granted. Preserve old CLI compatibility, original project Skills and state. Never install unreviewed third-party plugin code or remove active runtimes.

- Deployment Manager: docs/factory/deployment.md. Separate trusted staging controller/runner and exact approved protected tag, workflow and immutable image. Do not expose deployment credentials/host Docker to workers. No production dispatch, automatic infrastructure changes or DB rollback; actual workflow/health receipts and human production handoff required.

- Infrastructure Manager: docs/factory/infrastructure.md. Use only an independent trusted operator staging runner and separately verified account/backend/inventory. Exact saved-plan digest, human review and distinct health confirmation; no worker credentials, destructive changes, production apply, auto-retry or Ansible apply. Never claim live IaC acceptance from test doubles.

- Operations Manager: docs/factory/operations.md. Optional trusted monitoring controller, read-only UptimeRobot key outside AI workers, no monitor mutation, raw log upload, production remediation or automatic worker activation. Review normalized incident candidates and obtain existing requirements/Gate 1 approvals before creating real development tasks. No live API or timer activation without explicit operator authorization.

- Control Center: docs/factory/control-center.md. Local loopback only, operator-configured private source files, sanitized fixed-field projections, session authentication, no command/approval/installation endpoints. Never publish or tunnel this server, mount credentials into workers, or infer live health from old receipts.
