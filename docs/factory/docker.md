# Phase 4 — Docker worker isolation (experimental)

Recommended WSL2 backend. Coordinator, Git repository, worktree metadata, gate
state and commits remain on host. Each worker receives a disposable copy of
tracked regular files, exchange directory, and only its provider's dedicated
Docker named volume. No host home, Windows drives, Docker socket, source
checkout, Git metadata or coordinator state are mounted.

Docker is defense in depth, not a guarantee against hostile code. Docker daemon
access is powerful; a worker can read its own subscription credentials, and
ordinary bridge networks do not enforce domain-level egress. Use trusted
images/projects and separate WSL environment; configure restricted outbound
access including blocking host services and metadata. Never expose Docker API
to agents. Disable paid extra usage in both accounts. No permission/sandbox
bypass: if nested Codex/Claude sandbox fails, stop and investigate, never use
privileged containers or disable seccomp.

## Setup: Docker Desktop Linux containers / WSL2

Enable WSL integration for your Ubuntu distribution. Use Linux paths under
home, not /mnt/c, and non-root user with Docker access. Verify local socket:
```bash
docker --host unix:///var/run/docker.sock version
id
```
Rootless/custom/remote daemon contexts are not supported by this POC.

From Orchestrator-skills development branch, choose verified exact CLI versions
from official release/package information, and a verified Node base image digest.
No subscription credentials used at build time. Dockerfile-specific ignore file
excludes unrelated repository files from build context. APT/npm transitive
dependencies are not fully pinned; inspect/pin resulting image ID.

```bash
: "${BASE_IMAGE:?verified node image digest required}"
: "${CODEX_VERSION:?exact Codex npm version required}"
: "${CLAUDE_VERSION:?exact Claude Code npm version required}"
docker build -f docker/factory/Dockerfile -t orchestrator-factory:local \
  --build-arg BASE_IMAGE="$BASE_IMAGE" \
  --build-arg CODEX_VERSION="$CODEX_VERSION" \
  --build-arg CLAUDE_VERSION="$CLAUDE_VERSION" \
  --build-arg WORKER_UID="$(id -u)" --build-arg WORKER_GID="$(id -g)" .
IMAGE="$(docker image inspect orchestrator-factory:local --format '{{.Id}}')"
python3 scripts/factory_docker_smoke.py --image "$IMAGE"
```

Smoke checks non-root, network none, readonly root/policy, no Docker socket or
.git, and scratch write. No CLI login/model calls. Failure retains scratch
path and possible container name for reconciliation.

## Dedicated accounts and network

Provision a dedicated bridge network with approved egress restrictions before
running; Docker network creation alone is not an allowlist. The example assumes
the network already exists. One namespace per factory, no reuse across factories.
```bash
NETWORK=factory-yumewan-net
NS=yumewan
docker network inspect "$NETWORK"
for PROVIDER in claude codex; do
  docker volume create --label "factory.namespace=$NS" \
    --label "factory.provider=$PROVIDER" "factory-$NS-$PROVIDER"
done
```
Only labelled local volumes without driver options are accepted (no host bind
backing). One active worker per provider volume; Claude and Codex can run in
parallel. Do not log in while a worker owns that volume.

Perform interactive subscription login yourself; never copy host auth or API
keys. Preserve actual approved permission posture in account settings. Use the
same image/UID/network/volume for login as workers (no project mount):

```bash
docker run --rm -it --pull never --network "$NETWORK" \
  --user "$(id -u):$(id -g)" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=512m \
  --mount "type=volume,source=factory-$NS-codex,target=/home/factory" \
  --entrypoint codex "$IMAGE" login --device-auth

docker run --rm -it --pull never --network "$NETWORK" \
  --user "$(id -u):$(id -g)" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=512m \
  --mount "type=volume,source=factory-$NS-claude,target=/home/factory" \
  --entrypoint claude "$IMAGE" auth login
```

Follow CLI login instructions. If volume not writable under non-root UID,
investigate mapping/ownership; do not loosen permissions. Dedicated volumes
contain sensitive credentials; never publish them. Subscription login is checked
inside the actual worker before model invocation. Failure holds that provider,
no API fallback.

## Launch

Initialize scheduler and approved plan per [worktrees.md](worktrees.md) and
[launcher.md](launcher.md). Set ROOT to actual private scheduler root, save
Docker configuration outside project:
```bash
python3 - "$IMAGE" "$NETWORK" "$NS" > "$HOME/factory-docker.json" <<'PY'
import json, sys
print(json.dumps(dict(zip(("image", "network", "namespace"), sys.argv[1:]))))
PY
chmod 600 "$HOME/factory-docker.json"
python3 scripts/factory_launcher.py --root "$ROOT" run \
  --plan /absolute/approved-launch.json \
  --docker-config "$HOME/factory-docker.json" \
  --isolated-environment-confirmed --subscription-only-confirmed
```
Status/stop commands unchanged. Each container uses immutable image ID, no
pull, non-root UID/GID, readonly root, drop all capabilities, no-new-privileges,
default Docker seccomp, init, no restart, 2 CPUs, 4 GiB RAM, 256 process limit
and 512 MiB /tmp. Host scratch bind is NOT disk-quota enforced: 1 GiB and 30,000
entries checked at export/import; arrange disk quotas or disposable storage for
stronger limits. Existing root .claude/.codex/.orchestrator/.github and
AGENTS.md/CLAUDE.md are readonly overlays; other scope changes are rejected on
import, not prevented inside scratch.

Only clean tracked regular files are exported; secret-like paths, symlinks,
submodules and hardlinks rejected (including .env.example). Independently
review secret content before approval; this is not a content scanner.
Git metadata is not copied, so Git-dependent hooks/builds must tolerate snapshot
or stop. Codex skip-git-repo-check applies only to snapshot. Project-specific
SDKs (Flutter etc.) are not included: extend trusted image without increasing
runtime privileges. Keep caches/generated output in temporary storage; new
ignored files and unapproved files are refused rather than silently committed.

On successful CLI result, actual container exit is verified before removal.
Complete snapshot diff is validated, host checkpoint and destinations checked,
and only approved changed paths imported. Trusted coordinator commits and
submits for independent Gate 2/review. No auto-accept or merge. Failed/stopped/
rejected scratch changes remain privately available, not imported automatically.
Inspect before deciding whether to import an approved checkpoint manually or
restart from clean host checkpoint. No automatic deletion of retained snapshots.

Stop requests stop actual container, not just Docker attach client; verify
state and remove only exact known ID. Daemon failure, uncertain create/stop or
lost ownership keeps lease running. Inspect private
ROOT/runs/RUN_ID/F-xxx/container.json (name and ID) and actual container state
before reconciliation; never release lease while uncertain. No automatic broad
cleanup.

## Acceptance

Run stdlib tests, then account-free Docker smoke, then disposable one-file
project with real logged-in worker for each provider. Verify actual billing,
permission denial, Git diff, stop, resume and unchanged main. Finally run one
Claude and one Codex worker concurrently. Only then enable nightly scheduling.

Developer environment has no Docker CLI/daemon and no user WSL access:
image build, smoke, CLI login, nested sandbox, volume permissions, egress and
real parallel Docker execution remain unverified. Automated tests use real
local Git repositories and fake Docker transport, no accounts/network.

References: [Docker run flags](https://docs.docker.com/reference/cli/docker/container/run/),
[bind mounts](https://docs.docker.com/engine/storage/bind-mounts/),
[Claude CLI setup](https://code.claude.com/docs/en/setup),
[Codex auth](https://learn.chatgpt.com/docs/auth).

After actual live acceptance, use the opt-in [nightly scheduler](nightly.md). No timer has been installed or enabled.
