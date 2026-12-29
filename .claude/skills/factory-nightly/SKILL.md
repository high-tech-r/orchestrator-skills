---
name: factory-nightly
description: Plan, arm, monitor and report on approved time-bounded nightly Docker factory runs; no self-approval or automatic retries.
---

Read [nightly.md](../../../docs/factory/nightly.md), working agreement and existing gates.

- Human operator prepares a limited schedule, approved plan/config, actual Docker acceptance evidence and confirms isolation and subscription-only billing. Never arm from worker-generated consent.
- Use factory_nightly.py tick only with valid operator arming. A held provider or failed attempt stays held during that approval. No automatic resume.
- Pause stops new starts and requests current batch shutdown. Verify actual containers and leases before reconciliation.
- Review JSON/Markdown receipts, clarify unknown/unverified states, and independently validate Gate 2 and Tier checkpoints. Never merge or deploy automatically.
- Timer files are optional templates; installing/enabling timers or changing Windows/WSL power settings requires operator action.
