# Module Manager — selective Phase 1–11 installation (experimental)

Keep the original Orchestrator-skills, its project Skills, hooks, workflow, Tier rules and standalone Factory script paths unchanged. The optional Module Manager installs only the selected Factory runtime files plus required dependencies into a separate private directory. It is not an OS sandbox, authority/approval system, or an installer of external services. No model, credential, network request, Git mutation, Docker build, service installation or store deployment occurs during configuration and installation. The existing project and user-owned runtime roots remain separate. WSL2/Linux and Python 3.10+ (stdlib only).

## Catalog

| Module ID | Phase | Required modules (transitive implied) | CLI commands |
|---|---:|---|---|
| `core` | 0 | always included | module management itself |
| `agent_bridge` | 1 | core | `review`, `review-queue` |
| `worktree_manager` | 2 | core | `worktrees` |
| `worker_launcher` | 3 | agent_bridge, worktree_manager | `worker` |
| `docker_backend` | 4 | worker_launcher | `docker-smoke` (Docker config for `worker`) |
| `nightly_scheduler` | 5 | docker_backend | `nightly` |
| `multimedia_manager` | 6 | worktree_manager, agent_bridge | `assets`, `image-check`, `audio-check`, `model-check` |
| `release_manager` | 7 | core | `release` |
| `deployment_manager` | 8 | core | `deploy`, `compose-deploy` |
| `infrastructure_manager` | 9 | core | `infra` |
| `operations_manager` | 10 | core | `ops` |
| `control_center` | 11 | core | `control` |

Core includes shared Git validation, scoped diff/state/lock/receipt primitives and Module Manager. Existing project lifecycle Skills are **not replaced or copied** by this bundle. Phase 2 originally added the audio mechanical check; both audio and image checks now belong to multimedia. Media generation runs only with the generators named in an approved asset manifest. Multimedia no longer requires the coding launcher (but does require worktree coordination for publication). Release no longer imports the worktree scheduler or worker launcher: Codemagic operations can be installed independently. Nightly can operate without multimedia; if an existing asset store cannot be read by the optional module, its asset report is explicitly unavailable. The selected Docker build context includes the shared runtime dependency. No new Python packages.

All module names, file ownership, commands, dependencies and external prerequisites live in the reviewed built-in catalog `scripts/factory_modules.py`. `catalog` and `plan` output machine-readable JSON for the optional local Control Center. They do not accept arbitrary command paths, shell snippets, URLs, third-party module installers, or plugin code. A future plugin system or Web API must independently enforce operator authorization and trusted package verification. Module ID/schema version is not an external package version or provider compatibility guarantee.

## Configure and install

From a trusted clean framework checkout. Store configs and bundles outside repository, worktree, coordinator state and worker mounts. `factory.yaml` deliberately uses strict **JSON syntax (a YAML 1.2 subset)** to avoid PyYAML dependency. YAML indentation syntax, anchors, arbitrary keys and duplicate keys are rejected. The configuration has schema, requested modules and explicit disabled modules; dependencies are resolved automatically and shown before installation. An explicitly disabled required dependency is refused, not silently reenabled. Configuration and bundle target must be new paths; no overwrite. The operator chooses a profile; no profile silently enables services.

```bash
# List all modules, their external requirements, and available presets
python3 -B scripts/factory_modules.py catalog

# Example: only the separate release manager, no AI agents or worker launcher
CFG="$HOME/factory-release.yaml"
BUNDLE="$HOME/factory-release-runtime"
python3 -B scripts/factory_modules.py configure --profile release --output "$CFG"
python3 -B scripts/factory_modules.py plan --config "$CFG"
python3 -B scripts/factory_modules.py install --config "$CFG" --bundle "$BUNDLE"
python3 -B scripts/factory_modules.py verify --bundle "$BUNDLE"
python3 -B scripts/factory_modules.py run --bundle "$BUNDLE" release -- --help
```

Profiles: `minimal` (core only), `review`, `development` (Docker + prerequisites, no nightly), `nightly`, `multimedia`, `release`, `deployment`, `infrastructure`, `operations`, `control_center`, `web_service`, `mobile_game` and `full`. Use `configure --profile minimal --module worktree_manager --module multimedia_manager ...` for custom selection. To deselect an independent module use `--disable release_manager` (e.g., from full); if another selected module requires it, configure fails and reports the dependency conflict. Example config: [modules.example.yaml](../../templates/factory/modules.example.yaml).

`install` copies exactly the fixed allowlisted files of resolved modules. All files are read and hashed first, then installed to a new owner-only bundle (0700); the final lock pins the configuration and SHA256 of installed files. Incomplete bundles lack a valid lock. `verify` checks exact files and directories, no symlinks, and hashes, so accidental drift/foreign files are rejected. No external dependencies downloaded; the catalog lists prerequisites, which the operator provisions after review. Runtime state, approvals, credentials, logs, asset files and project checkout are **not** copied. The lock is local integrity evidence, not a signature or a malicious same-user defense. Trust the source checkout, owner and OS boundary. Do not mount the bundle or its config/approvals into workers.

## Execute selected modules

```bash
# The resolved commands are shown by plan/verify. Arguments are forwarded
# to the exact original CLI; all original approvals and checks still apply.
python3 -B scripts/factory_modules.py run --bundle "$BUNDLE" release -- --root "$HOME/private-release-state" report
# From a selected Docker development bundle:
python3 -B "$BUNDLE/scripts/factory_modules.py" run --bundle "$BUNDLE" docker-smoke -- --help
```

Module Manager rejects unknown or disabled commands before launching anything, uses fixed script paths and no shell, and returns the actual child exit code. When the Docker module is missing, the launcher rejects `--docker-config` without creating a worker run. The bundle also supports original standalone commands (use `python3 -B` to avoid bytecode files); they remain deliberately available for compatibility, not an enforcement layer for full source checkouts. Follow the actual module docs, especially live acceptance and original permission/approval requirements. Do not infer that selecting a module grants permission to call providers, generate media, arm timers or publish releases.

For Docker image creation use the selected bundle as build context and the existing `docker/factory/Dockerfile` with verified CLI versions/image and dedicated environment. For nightly timers, use the existing opt-in templates with absolute paths within the selected bundle only after live acceptance and explicit scheduling approval. Direct timer calls use the legacy entrypoint; verify selected bundle first and use `-B` when invoking Python (the template uses it). Module Manager's verification is not a substitute for stopping/monitoring existing external processes.

## Modify selection / rollback / upgrades

Do not mutate an installed bundle or remove files in place. Produce a new config and a new private bundle from a trusted full framework checkout, review `plan` and `verify`, then update your invocation paths only after quiescing the old runtime. Stop/disable old schedules and confirm all processes/containers, leases, store builds and receipts before switching. Disabling a module is a selection change, **not** a cancellation of an existing job or a store rollback. Keep old bundle, independent private state and approvals for recovery/review; direct data migration or deletion is not automated. Existing Factory states can continue using legacy entrypoints; the schema of scheduler/assets/nightly/release data is unchanged. Never reuse a live root concurrently between old/new bundles. Repin a project only after separate review. Existing Skills and repository files remain unchanged by bundle installation.

This is the first version of Module Manager, not a dynamic third-party plugin manager. Upgrades and removal are side-by-side/new deployment only, so a failed or unwanted configuration can be abandoned without overwriting the active installation. Optional Control Center plans and downloads a configuration only; no automatic package install, service setup, in-place migration or live provider acceptance.

## Acceptance

Run `python3 -B -m unittest discover -s tests -v` from the full framework. New tests validate dependency closure, disabled dependency refusal, custom configurations, exact selective bundles, command dispatch and actual subprocess help for all installed entrypoints, independent release and multimedia without coding workers, integrity/extra file rejection, old entrypoint compatibility, and no overwrite. Real Docker/provider accounts and active nightly/store flows remain unverified. Unit/CLI tests do not constitute release or Gate 2 authorization for any real project.
