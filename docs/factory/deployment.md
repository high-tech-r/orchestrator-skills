# Phase 8 — Deployment Manager (opt-in, experimental)

A separate operator-owned deployment ledger and GitHub Actions adapter for protected, reviewed staging releases on an on-premise or cloud Linux Docker host. A second host-side Compose adapter updates one existing stateless service by immutable image digest, verifies running image identity and Docker health, and attempts rollback to the previously healthy image on a definite failure. No IaC provision, public DNS/Tunnel changes, migrations, production API dispatch, automatic Git push/tag creation or changes to existing project pipelines. Production is a separately approved **same-artifact manual handoff**; existing server deploy scripts remain authoritative. No external actions during module installation.

## Architecture and safety

- Factory coding workers, deployment controller, staging runner and production runner must be separate trust boundaries. Never give coding workers release tokens, SSH keys, GHCR credentials, Docker socket, controller state or permission to dispatch infrastructure workflows. Docker daemon access is privileged; use a dedicated host or VM and OS principal. Do not run PR/untrusted jobs on self-hosted deployment runners.
- Deployment Manager dispatches **only** `factory-deploy-staging.yml` in the approved private GitHub repository with a protected immutable `factory-deploy/...` tag, exact full SHA and workflow SHA256. GitHub API version 2026-03-10 returns the exact run ID; older 204/no-ID behavior is treated as uncertain, never inferred from the newest run. No retries, API URL overrides, arbitrary shell/SSH or production dispatch.
- The artifact is already built, tested, scanned and pushed to GHCR by trusted CI. Specify `ghcr.io/owner/image@sha256:...`, not a mutable tag. Check artifact provenance/attestation and correspondence with reviewed source and Gate 2 independently. The Compose adapter also verifies OCI source and revision labels, which alone are not cryptographic proof.
- An operator explicitly approves staging once (24-hour window). Durable dispatch intent precedes network POST; reconcile exact remote run on failure, never blindly re-dispatch. Only one private controller root per deployment ID. The dedicated host maintains its own persistent ID ledger and prevents replay; GitHub concurrency group and a host lock prevent concurrent replacement. No duplicate roots or competing deployment paths on the same service. GitHub Actions environment protections depend on plan/repository visibility; verify actual availability, do not assume reviewers are enforced. Keep production workflow separate and require human protection even if that means manual release outside this controller.
- Build/workflow success does not mean actual deployment or healthy application. Accept only a matching host receipt and independently reviewed health and regression evidence. A cancellation request is not rollback; a terminated runner can leave an uncertain host intent. Rollback is limited to one compatible, previously cached application image. Do not automatically reverse DB migrations, persistent volume changes, infrastructure, secrets or data. This adapter rejects production config and is for a pre-provisioned existing stateless staging service, not a general database orchestrator.

## Select the module

```bash
CFG="$HOME/factory-deployment.yaml"
BUNDLE="$HOME/factory-deployment-bundle"
python3 -B scripts/factory_modules.py configure --profile deployment --output "$CFG"
python3 -B scripts/factory_modules.py plan --config "$CFG"
python3 -B scripts/factory_modules.py install --config "$CFG" --bundle "$BUNDLE"
python3 -B scripts/factory_modules.py verify --bundle "$BUNDLE"
```

Includes Core and Deployment Manager only. No AI CLI, Docker worker backend, paid model API or mobile release dependency. Host adapter requires Docker Compose v2 on the actual host; module setup does not install Docker. Provision a separately verified bundle on the staging runner.

## 1. Prepare the trusted staging host

Use an existing dedicated service with an already healthy digest-pinned baseline, pre-provisioned Compose project, dedicated runner label, local private read-only registry auth and no production secrets. Host Compose config must consume `${FACTORY_IMAGE:?required}` for exactly one service, not use `build`, and define a meaningful healthcheck (e.g. application readiness, not merely process existence). Keep root Compose and all referenced files/env/config/operator variables under trusted control. Digest pin covers only the root Compose file. Do not run migrations or other startup side effects in this adapter. Review Compose entrypoints/volumes/network/privileges, including image code, before using it. The adapter uses the local Docker daemon only; the explicit staging label is not by itself isolation. Keep the service independent of any existing deployment mechanism, use a dedicated staging namespace, and use the host ledger's current digest for any subsequent Compose command.

Fill [deployment-host.example.json](../../templates/factory/deployment-host.example.json) with actual absolute trusted path, SHA256 of the root Compose file, repository, project, image repository, service and timeout. `init` reads actual baseline health and image ID without changing Docker state. State root must be a new canonical private path, separate from controller and source checkout.

```bash
python3 -B "$BUNDLE/scripts/factory_modules.py" run --bundle "$BUNDLE" compose-deploy -- \
  --root /absolute/private/staging-state --config /absolute/private/staging-host.json \
  init --image 'ghcr.io/owner/app@sha256:ACTUAL_64_HEX' --operator-confirmation
```

Template [factory-deploy-staging.example.yml](../../templates/factory/factory-deploy-staging.example.yml) must be reviewed and adapted, then installed **by the operator** in the project's `.github/workflows/factory-deploy-staging.yml`. It is dispatch-only, uses exact inputs and run name, checks tag and SHA, forbids rerun attempts, has an explicit staging environment, serial concurrency, dedicated runner and no checkout of project source on the privileged host. Configure repository/environment variables with absolute trusted host bundle/config/state paths; use runner auth provisioned separately. Workflow must exist on default branch for dispatch; never merge or install it automatically. Require protected tag creation/update/deletion rules, limit dispatch permissions, review workflow at tagged commit, and ensure no other workflow can deploy to this service. The workflow runs the trusted host-side adapter; its JSON output contains no secret and is available in the run log and private host state. Do not pass secret values in arguments/inputs. First setups/manual runs require actual authorization and acceptance.

## 2. Prepare a deployment candidate and dispatch

Use [deployment-plan.example.json](../../templates/factory/deployment-plan.example.json). `target` is `on-premise` or `cloud`; transport is the same GitHub Actions workflow, not an SSH or Cloudflare connection. Confirm already built/scanned artifact digest, original source/revision and provenance, Gate 2, required reviews, CI, staging isolation, backup/rollback compatibility, protected immutable tag and exact workflow; do not infer these from an AI report. Compute `git show "$SHA:.github/workflows/factory-deploy-staging.yml" | sha256sum` with `set -o pipefail` and verify local and remote tag. Keep approval evidence outside agents. One new root per unique deployment ID, preserve it throughout recovery. Never create a second root with same ID to retry.

```bash
D="$HOME/private-deployment-001"
P="$HOME/projects/your-project"
python3 -B "$BUNDLE/scripts/factory_deployment.py" --root "$D" init --plan /absolute/approved-deployment.json
python3 -B "$BUNDLE/scripts/factory_deployment.py" --root "$D" approve-staging \
  --evidence 'reference to reviewed gates, exact artifact, protected tag, staging configuration and rollback compatibility' --human-confirmation
# Only in trusted controller process; inject FACTORY_DEPLOY_GITHUB_TOKEN separately.
python3 -B "$BUNDLE/scripts/factory_deployment.py" --root "$D" dispatch --repo "$P"
python3 -B "$BUNDLE/scripts/factory_deployment.py" --root "$D" poll
python3 -B "$BUNDLE/scripts/factory_deployment.py" --root "$D" report
```

Use a narrowly scoped GitHub credential with Actions read/write for the dedicated repository, not a model API token, no credentials in JSON/CLI/logs, no token to worker. Verify cost/limits, protected repo and separation from production access. A token that can dispatch Actions may have broader workflow permissions; do not use it in a repo where the same token could bypass production controls. Use a dedicated deployment repository/controller if necessary. API requests fixed HTTPS host, no redirects, bounded reads/timeouts. Git verifies trusted clean checkout, origin, protected tag SHA remotely and locally, and workflow SHA256; tag protection itself is an operator prerequisite. `poll` validates exact run ID, event, revision, workflow, display title and attempt 1. `cancel` first verifies an active exact run then records intent; `poll` must confirm terminal state. Missing run ID, timeout, malformed response or interrupted dispatch is not proof of failure: inspect GitHub and host, then `reconcile --run-id ... --evidence ... --human-confirmation` after matching exact run, or `withdraw --evidence ... --human-confirmation` only with positively established no unaccounted effects. Both also work while `running`/`cancel_requested`, for a wrong or deleted run ID. Do not rerun GitHub job or recreate ledger to get past uncertainty.

Host operation: before effects, validate Compose consumes exact digest, pinned config and prior healthy service. Record durable intent. Pull reviewed digest, check OCI labels, identify image ID, apply with `--no-deps --no-build --pull never`, wait for real Docker health at exact image ID. On definite failure after update, reapply previous locally cached digest and check real health; mark `rolled_back` only if confirmed. Pull/label failure with confirmed prior healthy service gives `unchanged`. A timeout while only downloading also gives `unchanged` if the prior service is confirmed healthy. Any later Docker timeout/disconnect or interrupted process may leave daemon effects alive: retain `recovery_required`/`applying`, do not race with rollback or release lock state by guessing. In any failure, workflow exits nonzero. Inspect host state, actual containers and external side effects, then run `reconcile --image ... --evidence ... --operator-confirmation`: it records the previous or the attempted image only if that one is running and healthy. No automatic recovery/force/reset. Time limit is a polling limit, Docker commands may delay it. The adapter does not automatically publish a health endpoint through Cloudflare or claim public access, and no data rollback is attempted.

## 3. Independent verification and production handoff

Copy the actual JSON receipt from the specific successful run's log/private host state to a private file after checking run identity, image digest, health, independent smoke/regression tests including external service path, and rollback/DB compatibility. The controller mechanically matches ID, environment, commit, image, run ID, previous image and `healthy` status. This is operator-supplied evidence, not cryptographically authenticated provider attestation. `workflow_succeeded` alone is not acceptance.

```bash
python3 -B "$BUNDLE/scripts/factory_deployment.py" --root "$D" confirm-staging \
  --receipt /absolute/verified-staging-receipt.json --evidence 'actual smoke/health evidence' --human-confirmation
python3 -B "$BUNDLE/scripts/factory_deployment.py" --root "$D" approve-production \
  --evidence 'human-approved exact digest, production backup/migration/rollback plan' --human-confirmation
```

The operator can now use the **existing independently protected production workflow** to deploy the same digest, not rebuild or point to another tag. The manager does not trigger it. After verifying actual production health and same artifact, `confirm-production --receipt ... --evidence ... --human-confirmation` records the independently observed production receipt (same fields as staging, environment production, distinct run ID). A production receipt is not created by the staging adapter. Never claim production healthy if no production operation occurred. In production, rollback must be application/DB specific; never downgrade schemas automatically.

## Yumewan and future infrastructure

Yumewan's existing `server-deploy.yml` builds app/DB images and deploys via a dedicated self-hosted runner, handles backup, forward-only migrations, health and app image rollback. It uses `sha-...` image tags today and deploys multiple services. Reuse those project-specific safeguards; do **not** replace them with this single-service staging example or dispatch its existing production workflow. Adapt a new staging-only workflow and immutable digest/receipt interface separately after review. Cloudflare Tunnel remains the ingress/publication path; this phase does not create/edit tunnels, DNS, environments, runner registrations, OS or infrastructure. Terraform/OpenTofu/Ansible and broader deployment backends can be added as independent future modules. No direct live integration with Yumewan, GitHub, GHCR or Docker has been performed.

References: [GitHub workflow dispatch REST API](https://docs.github.com/en/rest/actions/workflows?apiVersion=2026-03-10), [workflow runs](https://docs.github.com/en/rest/actions/workflow-runs?apiVersion=2026-03-10), [deployment protection rules](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments), [secure use](https://docs.github.com/en/actions/reference/security/secure-use).
