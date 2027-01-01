# Infrastructure Manager — Phase 9 (experimental)

Opt-in, independent from AI workers, CI deployment and store release. Terraform or OpenTofu uses a saved binary plan; Ansible only runs syntax/check/diff. No automatic provider install, state initialization, import, destroy, production apply, retry or rollback. Installation itself performs no cloud or host operations. The existing GitHub Actions/Cloudflare Tunnel architecture is unchanged.

## Trust boundary

An operator-owned runner, OS identity and staging cloud account/project, state backend and credentials are mandatory. Do not mount these into coding workers. Use reviewed, pinned CLI binaries, providers, modules, Git commit and dependency lockfile. Review all source and referenced modules, hooks, provisioners, external data sources and Ansible plugins; these tools can execute arbitrary code. This wrapper is not a sandbox. A workspace name/Ansible group is not proof of target isolation. Check actual account ID, target hosts, state backend, provider aliases and cost exposure independently. Use a scoped short-lived token and separate staging resources. No production credentials. Limit network egress and assign a separate OS user/HOME; HOME/PATH can still select native credentials and plugins. CLI digest pins only the executable, not all dependencies.

## Install

```bash
python3 -B scripts/factory_modules.py configure --profile infrastructure --output "$HOME/factory-infra.yaml"
python3 -B scripts/factory_modules.py install --config "$HOME/factory-infra.yaml" --bundle "$HOME/factory-infra-runtime"
python3 -B scripts/factory_modules.py verify --bundle "$HOME/factory-infra-runtime"
```

The same standalone CLI is available at scripts/factory_infrastructure.py; invoke with python3 -B. Each change gets a new absolute private ledger path, outside the repository and engine cache. No worker access. Do not reuse or remove live ledgers.

## Terraform / OpenTofu

Use the JSON [manifest example](../../templates/factory/infrastructure-terraform.example.json); for OpenTofu choose engine tofu and the canonical executable path/hash. The IaC root must be a tracked subdirectory of a clean exact-commit checkout; include the reviewed .terraform.lock.hcl, with no ignored/untracked files or symlinks. Use only reviewed immutable modules. Configure the state backend separately before init: use dedicated staging remote state with locking, or an independently verified private external local state (never in the checkout). The wrapper does not verify backend/account identity. Initialize the external engine data directory manually under the trusted runner, review backend and create/select the staging workspace once, e.g. TF_DATA_DIR=/absolute/private/staging-tf-data terraform init -lockfile=readonly followed by terraform workspace select staging (with the same TF_DATA_DIR). Do not use production or migrate existing state. Export only the intended allowlisted credentials. Do not store secret values in manifests, source, evidence, or commit messages; use native provider authentication. Non-secret account inputs may live in reviewed tracked tfvars. The wrapper does not forward arbitrary TF_VAR or TF_CLI_ARGS.

```bash
CLI="$HOME/factory-infra-runtime/scripts/factory_infrastructure.py"
ROOT="$HOME/private-infra-change-001"
REPO=/absolute/trusted/staging-iac-checkout
python3 -B "$CLI" --root "$ROOT" init --manifest /absolute/private/infra-manifest.json
python3 -B "$CLI" --root "$ROOT" plan --repo "$REPO" --operator-confirmation
python3 -B "$CLI" --root "$ROOT" report
```

Review the full saved plan privately using the same pinned executable, directory, environment and TF_DATA_DIR: terraform show "$ROOT/saved.plan" (or tofu show). Check names, values, permissions, networking, dependencies, data effects, state and budget beyond the sanitized counts. Terraform JSON and binary plans may contain plaintext secrets. Logs and plans are owner-readable only; never upload them or place them in agent reports. Secure storage/retention is an operator duty. Source and binary are hashed; additions and in-place updates may proceed to human review only. Deletion/replacement, import/move/deposed, unknown actions, drift, deferred/incomplete plans and failed checks are blocked. In-place updates can still be destructive at the service/data level; human judgment is mandatory. No changes need no apply.

```bash
# After independent human review of exact plan and staging account:
python3 -B "$CLI" --root "$ROOT" approve --sha256 <saved-plan-sha256> --human-confirmation --evidence "ticket STAGE-001 reviewed"
python3 -B "$CLI" --root "$ROOT" apply --repo "$REPO" --operator-confirmation
# After checking actual provider resources and service health:
python3 -B "$CLI" --root "$ROOT" confirm --human-confirmation --evidence "ticket STAGE-001 actual health verified"
```

Approval expires after 24 hours; apply checks commit, directory hash, executable hash and saved-plan digest again, and uses the exact saved plan (never re-plans). Backend locking enabled. Before apply, durable intent is recorded. At the time limit, on Ctrl-C, a closed terminal or a plain kill the engine gets one interrupt and up to 300 seconds to save its state and release its lock before it is killed; pressing Ctrl-C again does not shorten this. A timeout, interruption or partial provider failure is not a rollback; reconcile actual provider state and ledger manually. An interrupted planning/applying state must not be replayed. Use withdraw with human confirmation and evidence after reconciliation; start a new change ledger with a new plan if needed. Confirm is human evidence, not active monitoring. Flags and ledger are not authentication or malicious same-user defenses. CLI output read size is bounded; disk usage during child process and any descendant processes require OS-level limits.

## Cloudflare example

[Starter HCL](../../templates/factory/cloudflare-staging.example.tf) is an isolated new test tunnel with a 404 catch-all only. Copy and rename to main.tf in reviewed staging IaC, add non-secret staging account ID and dedicated backend, generate/review lockfile using official provider, then commit. No token output or DNS, public route, Access change or connector service. Provider version constraint is illustrative; use an exact reviewed lock and confirm schema with installed provider. A later separately approved change can manage DNS CNAME, ingress, Access policies and connector provisioning. Never import/migrate current on-premise tunnel or alter existing DNS without a separate inventory and migration plan. Costs/quotas are provider-dependent; no cloud API is called by installing Factory.

## Ansible on-premise simulation

Copy [playbook](../../templates/factory/ansible-staging.example.yml), [inventory](../../templates/factory/ansible-inventory.example.ini) and adapt [manifest](../../templates/factory/infrastructure-ansible.example.json) in a dedicated staging checkout. Replace placeholder host with an explicitly verified staging host, verify SSH host keys / credentials, then use init, plan and report as above. It invokes syntax-check and check/diff limited to staging. Check mode is a simulation and unsupported modules may do nothing; tasks can also override check mode and execute real side effects. Review all playbooks and dependencies, use a disposable staging host and least privilege; never run on production. No Ansible apply or approval from this ledger. Changes to live on-premise systems remain separate human-controlled workflows.

## Acceptance

Stdlib unit tests use temporary Git repos and fake engines only. No Terraform/OpenTofu/Ansible binary, external account, remote backend, Cloudflare API call or SSH host is validated by these tests. Before real staging usage, verify actual binary versions, lockfile, remote state isolation, provider auth, diff and failure behavior in disposable infrastructure; verify actual results on the provider. No existing project or production change.

References: [Terraform JSON format](https://developer.hashicorp.com/terraform/internals/json-format), [Terraform plan](https://developer.hashicorp.com/terraform/cli/commands/plan), [Terraform show](https://developer.hashicorp.com/terraform/cli/commands/show), [OpenTofu plan](https://opentofu.org/docs/cli/commands/plan/), [Ansible check/diff](https://docs.ansible.com/ansible/latest/playbook_guide/playbooks_checkmode.html), [Cloudflare provider](https://registry.terraform.io/providers/cloudflare/cloudflare/latest/docs).
