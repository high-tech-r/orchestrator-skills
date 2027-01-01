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

Workers sit on an internal network with no route out. A separate proxy container
is the only exit and tunnels HTTPS to exact approved hosts on port 443. The
backend refuses to start workers if the proxy is missing or differs from the
approved configuration. One namespace per factory, no reuse across factories.
```bash
NS=sample
NETWORK="factory-$NS-in"
OUTBOUND="factory-$NS-out"
docker network create --internal --label "factory.namespace=$NS" \
  -o com.docker.network.bridge.gateway_mode_ipv4=isolated "$NETWORK"
docker network create --label "factory.namespace=$NS" "$OUTBOUND"
for PROVIDER in claude codex; do
  docker volume create --label "factory.namespace=$NS" \
    --label "factory.provider=$PROVIDER" "factory-$NS-$PROVIDER"
done
```
Save the configuration outside the project, then start and test the proxy:
```bash
python3 - "$IMAGE" "$NETWORK" "$OUTBOUND" "$NS" > "$HOME/factory-docker.json" <<'PY'
import json, sys
value = dict(zip(("image", "network", "outbound", "namespace"), sys.argv[1:]))
value["egress_hosts"] = ["auth.openai.com", "chatgpt.com"]
print(json.dumps(value))
PY
chmod 600 "$HOME/factory-docker.json"
python3 scripts/factory_egress.py up --docker-config "$HOME/factory-docker.json"
python3 scripts/factory_egress.py probe --docker-config "$HOME/factory-docker.json"
```
`log` shows approved and refused host names, and the seconds spent on lookup and
connection. Isolated DNS answers SERVFAIL even when healthy, so `probe` also
requires the proxy to resolve the same names just before and after. A pass
describes that moment only; the main evidence is that direct connections have no
route. Run `probe` only while idle: it refuses to start beside a worker, and a
supervisor stops its worker if it observes a probe or any unregistered container.
This is not a lock; one that comes and goes between two checks is not noticed.
`down` removes the proxy when no
worker runs. To change hosts or image: `down`, edit the file, `up`, `probe`.
Rebuilding the same tag can delete the old image, so run `down` first.
While a worker runs, the coordinator rechecks proxy and network identity about
every 5 seconds and before accepting a result. Each worker must stay on the
internal network only. A change stops the worker and blocks the task
(`egress_changed`); a change found before start is reported as `launch_rejected`. This detects changes; it cannot prevent them.
The proxy does not restart after a reboot; run `down` and `up` again.
The two hosts above were enough for Codex login and one small task. Refused
ab.chatgpt.com (telemetry) and *.oaiusercontent.com (purpose unknown) were not
needed. Claude workers also need api.anthropic.com and platform.claude.com. Add any
other host only after a refusal in `log` and operator review.

### Swallowed-error check before import

Project hooks do not run in workers. After a worker ends and before anything is
imported, the coordinator applies this repository's honesty detectors from its own
copy ([factory_honesty.py](../../scripts/factory_honesty.py)). It looks for
swallowed exceptions and null authorization values that the worker added; the same
problem already present in the file does not count.

The coordinator first freezes both versions of every changed file under `import/`
in the private run folder. The check reads that copy and the import uses the same
copy, verified by hash and mode. If the workspace or the host worktree changed in
the meantime, nothing is imported. Stop requests and the batch deadline are checked
once more directly before the first file is replaced (import.json then says
`cancelled`). If replacing or its final record fails, the task is blocked with
`import_incomplete`. import.json in the run folder normally lists the files already
replaced, but the same disk problem can prevent its update: any status other than
`complete` or `cancelled`, including `started`, means unknown, not untouched. Compare
every listed file with `import/before` and `import/after` before resuming. Other host programs must
not write to the worktree meanwhile; a write between two replacements is not
detected. The check is a separate process with time,
memory and output limits; stop requests, the batch deadline and other workers stay
supervised while it runs.

- Found: the task becomes blocked with `honesty_review_required`, nothing is
  imported. See honesty-output.json in the private run folder. If the code is right,
  the operator reviews and imports it by hand; there is no override switch.
- Check failed, timed out, incomplete or could not read a file:
  `honesty_check_unavailable`, also blocked.
- Covered: Python, JavaScript/TypeScript, Dart, Ruby, PHP, Java, Kotlin, C#. Other
  changed files, such as Go, templates and SQL, are listed as not covered, and the
  submission states how many.

New Python test caches (`__pycache__/*.pyc`, `.pytest_cache`) are ignored and never
imported.

The project's Git hooks are also not run on the checkpoint commit of a Docker
worker: a hook such as `npm test` would execute the worker's files on the host,
outside the container. The submission says so. Run those checks yourself, in an
environment you trust for it, before accepting the task.

This is a pattern check, not proof. It cannot see a false success message, and a
block that merely mentions a word like log or error passes. Gate 2 and review
remain required. Natively started workers (without Docker) do not get this check.

It also does not replace the project's deny_guard and permission_gate hooks. Those
refuse an operation before it happens. A Docker worker is instead confined to its
container, its workspace copy and the allowed hosts, and only its final changes are
judged. Nothing undoes what it did inside, or sent to an allowed host. Do not use
Docker workers for a project that needs an operation refused beforehand.

### Nested CLI sandboxes and seccomp

Docker's default seccomp profile blocks the user namespace that the CLIs' own
sandboxes need. Workers use [seccomp.json](../../docker/factory/seccomp.json):
Docker v29.5.3's default (moby, Apache-2.0) plus clone/unshare only with
CLONE_NEWUSER, and mount, umount2 and pivot_root. The process still has no
capabilities, so mounts work only inside such a namespace. This exposes more
kernel surface to worker code than the default; it is an operator-approved
trade-off. The file hash is pinned; a changed file stops the worker. Recheck
the base profile when upgrading Docker. Never use seccomp=unconfined.

Both workers get this same profile.

Claude workers run Claude Code's Bash sandbox (bubblewrap and socat in the image)
with fixed settings: files may change only in the workspace, commands run only
inside the sandbox without network or login access, anything else is denied
without asking, and the worker refuses to start if the sandbox is unavailable.
Only Bash, Edit, Read and Write are available. Connectors, MCP servers, user
settings and hooks are off; hooks would run outside the sandbox, next to the
login. Project CLAUDE.md and permission deny/ask rules still apply; ask means
refused, as nobody can answer. Project settings may contain only those rules:
anything else, such as allow or additionalDirectories, and any hook stop the
worker before any CLI runs. So projects with hooks, including this repository,
cannot use Claude workers yet. That needs trusted checks outside the worker that
act before a tool runs and before a result is submitted.

Weaker than Codex: Claude's Unix-socket filter needs namespaces this seccomp
profile refuses, so it is off, and /proc is shared with the container. A command
can list the Claude process, but runs in its own process namespace and so cannot
address it by ID. `probe` confirms, for the paths it tries, that a command cannot
read that process's memory, environment or open files, and that the only socket
files it finds belong to Claude's own sandbox proxy. That proxy refused the two
destinations tried. It uses an artificial home, not the real login volume, and
says nothing about sockets or paths it did not try.

`probe` runs Python under `codex sandbox` with the worker's permission profile and
a fake credential. After a control run without the sandbox, it confirms that such
a command can write the workspace, but not /exchange or the login volume, cannot
read the login and has no network. It does not exercise apply_patch, MCP or other
tools of a real `codex exec`. It also runs the real Claude Code with the worker's
flags against a scripted API inside a container without network, login or model,
and checks each available tool. A refusal counts only if its text equals the one
known for the pinned CLI version. ChatGPT connectors are disabled by `--disable apps`,
and a tracked .codex/config.toml is refused. The Codex process itself still reads
its login and uses the proxy.

Limits: the proxy does not decrypt TLS. It restricts destinations, not data sent
to an approved host, and cannot detect domain fronting behind one.

Only labelled local volumes without driver options are accepted (no host bind
backing). One active worker per provider volume; Claude and Codex can run in
parallel. Do not log in while a worker owns that volume.

Perform interactive subscription login yourself; never copy host auth or API
keys. Preserve actual approved permission posture in account settings. Use the
same image/UID/network/proxy/volume for login as workers (no project mount):

```bash
docker run --rm -it --pull never --network "$NETWORK" \
  --env HTTPS_PROXY=http://factory-egress:3128 \
  --user "$(id -u):$(id -g)" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --tmpfs /tmp:rw,nosuid,nodev,size=512m \
  --mount "type=volume,source=factory-$NS-codex,target=/home/factory" \
  --entrypoint codex "$IMAGE" login --device-auth

docker run --rm -it --pull never --network "$NETWORK" \
  --env HTTPS_PROXY=http://factory-egress:3128 \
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
[launcher.md](launcher.md). Set ROOT to actual private scheduler root and use
the Docker configuration saved above:
```bash
python3 scripts/factory_launcher.py --root "$ROOT" run \
  --plan /absolute/approved-launch.json \
  --docker-config "$HOME/factory-docker.json" \
  --isolated-environment-confirmed --subscription-only-confirmed
```
Status/stop commands unchanged. Each container uses immutable image ID, no
pull, non-root UID/GID, readonly root, drop all capabilities, no-new-privileges,
the seccomp profile above, init, no restart, 2 CPUs, 4 GiB RAM, 256 process limit
and 512 MiB /tmp. Host scratch bind is NOT disk-quota enforced: 1 GiB and 30,000
entries checked at export/import; arrange disk quotas or disposable storage for
stronger limits. Existing root .agents/.claude/.codex/.orchestrator/.github and
AGENTS.md/CLAUDE.md are readonly overlays; other scope changes are rejected on
import, not prevented inside scratch.

Only clean tracked regular files are exported; secret-like paths, symlinks,
submodules and hardlinks rejected (including .env.example and project .mcp.json at any depth). Independently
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

WSL2 acceptance on 2026-12-30 covered a dedicated image, offline smoke,
new empty Codex volume permissions, unauthenticated worker refusal, and
stopping a running sleep container. The image creates CODEX_HOME with mode
0700 for initial volume population. Existing populated volumes are not
modified by a rebuild. Check ownership separately before login.
On 2026-12-31 one real Codex worker passed stop, resume, scoped import and
unchanged main (see [phase12.md](phase12.md)). On 2027-01-01 a Claude worker and a
parallel Codex/Claude run passed in a practice repository, and Codex workers had
completed tasks in a real one (see [live-verification.md](live-verification.md)). Automated tests use real
local Git repositories and fake Docker transport, no accounts/network.

References: [Docker run flags](https://docs.docker.com/reference/cli/docker/container/run/),
[bind mounts](https://docs.docker.com/engine/storage/bind-mounts/),
[Claude CLI setup](https://code.claude.com/docs/en/setup),
[Codex auth](https://learn.chatgpt.com/docs/auth).

After actual live acceptance, use the opt-in [nightly scheduler](nightly.md). No timer has been installed or enabled.
