"""Docker execution backend. Only disposable snapshots cross the host boundary.

Docker is not a strong hostile-code boundary. The daemon, image, project, account
volumes and egress policy must be operator-controlled; never mount docker.sock.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time

import factory_egress_proxy as egress_proxy
import factory_honesty as honesty
import factory_launcher as launcher
import factory_scheduler as scheduler
import factory_worktree as wt
from factory_worktree import FactoryError

MAX_FILES = 30000
MAX_BYTES = 1024 * 1024 * 1024
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
SAFE_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
POLICY_DIRS = {".agents", ".claude", ".codex", ".orchestrator", ".github"}
POLICY_FILES = {"AGENTS.md", "CLAUDE.md"}
# Docker's v29.5.3 default profile plus only what Codex's own sandbox needs.
SECCOMP = Path(__file__).resolve().parents[1] / "docker/factory/seccomp.json"
SECCOMP_SHA256 = "24ab5b0d0f050002a44b45d6062ffa8eada536fdc5fd6c490c94cf88511c8f19"
CONFIG_KEYS = {"image", "network", "outbound", "namespace", "egress_hosts"}
ISOLATED = "com.docker.network.bridge.gateway_mode_ipv4"
EGRESS_CHECK_SECONDS = 5
PROXY_ALIAS = "factory-egress"
PROBE_LABEL = "egress-probe"
PROXY_PORT = 3128
PROXY_URL = f"http://{PROXY_ALIAS}:{PROXY_PORT}"


def config(value):
    if not isinstance(value, dict) or set(value) != CONFIG_KEYS:
        raise FactoryError("Docker config requires image ID, internal network, outbound network, "
                           "namespace and approved egress_hosts.")
    if not isinstance(value["image"], str) or not IMAGE_ID.fullmatch(value["image"]):
        raise FactoryError("Use a locally inspected immutable image ID (sha256:...).")
    for key in ("network", "outbound", "namespace"):
        if not isinstance(value[key], str) or not SAFE_NAME.fullmatch(value[key]):
            raise FactoryError("Invalid Docker network or namespace name.")
    if ({value["network"], value["outbound"]} & {"host", "bridge", "none", "default"}
            or value["network"] == value["outbound"]):
        raise FactoryError("Use separate dedicated internal and outbound bridge networks.")
    hosts = value["egress_hosts"]
    if (not isinstance(hosts, list) or not 0 < len(hosts) <= 32
            or not all(egress_proxy.valid_host(h) for h in hosts) or len(set(hosts)) != len(hosts)):
        raise FactoryError("egress_hosts requires unique exact lowercase host names, no wildcards or IPs.")
    if not os.getuid() or not os.getgid():
        raise FactoryError("Run coordinator as a non-root user.")
    return value


def secret_path(name):
    return any(p.startswith(".env") or p in {".ssh", ".aws", ".gnupg", ".git", ".netrc",
                ".mcp.json", ".npmrc", ".pypirc", "credentials.json", "auth.json", ".credentials.json"} or
               p.endswith((".pem", ".key", ".p12", ".pfx", ".jks", ".keystore"))
               for p in name.casefold().split("/"))


def regular(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or path.resolve() != path):
        raise FactoryError("Snapshot contains a non-regular, linked or redirected file.")
    if info.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX):
        raise FactoryError("Snapshot contains a special permission bit.")
    return info


def digest(path, info):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return (h.hexdigest(), bool(info.st_mode & stat.S_IXUSR), info.st_size)


def scan(root):
    wt.canonical_dir(root)
    output = {}
    total = 0
    entries = 0
    def fail_walk(error):
        raise FactoryError("Cannot fully inspect worker snapshot.") from error
    for base, dirs, files in os.walk(root, followlinks=False, onerror=fail_walk):
        for name in dirs + files:
            entries += 1
            if entries > MAX_FILES:
                raise FactoryError("Snapshot has too many filesystem entries.")
            path = Path(base) / name
            relative = wt.tracked_path(path.relative_to(root).as_posix())
            if secret_path(relative):
                raise FactoryError("Credential-like or Git metadata path in snapshot.")
            if path.is_symlink() or path.resolve() != path:
                raise FactoryError("Symlink in worker snapshot.")
            if name in dirs:
                if not stat.S_ISDIR(path.lstat().st_mode):
                    raise FactoryError("Unexpected directory entry.")
                continue
            info = regular(path)
            total += info.st_size
            if total > MAX_BYTES:
                raise FactoryError("Snapshot exceeds 1 GiB limit.")
            output[relative] = digest(path, info)
    return output


def export_snapshot(source, target):
    """Copy only tracked regular files (not ignored files, .git, or secrets)."""
    if not wt.clean(source):
        raise FactoryError("Source worktree must be clean before snapshot export.")
    target.mkdir(mode=0o700)
    raw = wt.git(source, "ls-files", "--stage", "-z")
    paths = []
    total = 0
    for entry in raw.split(b"\0"):
        if not entry:
            continue
        try:
            meta, name = entry.split(b"\t", 1)
            mode, _, stage = meta.split()
            name = wt.tracked_path(name.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise FactoryError("Invalid tracked file entry.") from exc
        if name.casefold().endswith(".codex/config.toml"):
            raise FactoryError("Project Codex configuration could change worker tools; review and exclude it first.")
        if stage != b"0" or mode not in (b"100644", b"100755") or secret_path(name):
            raise FactoryError("Tracked secret-like path, symlink, submodule or unsupported file mode.")
        source_file = source / name
        info = regular(source_file)
        total += info.st_size
        if len(paths) >= MAX_FILES or total > MAX_BYTES:
            raise FactoryError("Source snapshot exceeds size/count limit.")
        paths.append((name, mode))
    for name, mode in paths:
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, destination)
        destination.chmod(0o755 if mode == b"100755" else 0o644)
    return scan(target)


def test_cache(name):
    """Files that running Python tests leaves behind; never part of a result."""
    parts = name.split("/")
    return ".pytest_cache" in parts or ("__pycache__" in parts and name.endswith(".pyc"))


def changes(before, after, scopes):
    changed = sorted(name for name in before.keys() | after.keys()
                     if before.get(name) != after.get(name) and (name in before or not test_cache(name)))
    for name in changed:
        if wt.protected(name) or not any(wt.within(name, scope) for scope in scopes):
            raise FactoryError("Docker worker changed a path outside the approved scope.")
    return changed


def verify_destination(target, before, after, changed):
    """The host worktree must still be what the worker started from."""
    if not wt.clean(target):
        raise FactoryError("Host worktree changed during Docker execution.")
    for name in changed:
        dest = target / name
        if dest.resolve() != dest:
            raise FactoryError("Redirected host destination.")
        if name in before:
            if digest(dest, regular(dest)) != before[name]:
                raise FactoryError("Host checkpoint differs from exported snapshot.")
        elif dest.exists() or dest.is_symlink():
            raise FactoryError("Unexpected host file at new destination.")
        elif wt.git(target, "check-ignore", "--quiet", "--", name, allow_one=True) == 0:
            raise FactoryError("Worker created an ignored file; do not import.")
        for parent in dest.parents:
            if parent == target:
                break
            if parent.exists() and not parent.is_dir():
                raise FactoryError("Host destination parent is not a directory.")


def copy_exact(source, dest, expected):
    """Copy a file and prove that the copy is the content that was scanned."""
    regular(source)
    shutil.copyfile(source, dest, follow_symlinks=False)
    dest.chmod(0o755 if expected[1] else 0o644)
    if digest(dest, regular(dest)) != expected:
        raise FactoryError("Worker result changed after it was scanned.")


def stage_changes(source, target, before, after, changed, folder):
    """Freeze both versions of every changed file; the check and the import use only these."""
    verify_destination(target, before, after, changed)
    for part, origin, versions in (("before", target, before), ("after", source, after)):
        (folder / part).mkdir(mode=0o700, parents=True)
        for name in changed:
            if name in versions:
                dest = folder / part / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                copy_exact(origin / name, dest, versions[name])


class ImportRefused(FactoryError):
    """The import did not happen, or did not finish; `outcome` is the reason shown to the operator."""

    def __init__(self, message, outcome):
        super().__init__(message)
        self.outcome = outcome


def apply_snapshot(source, target, before, scopes, after=None, interrupted=lambda: None, journal=None):
    """Prepare every file outside the worktree, verify again, then replace.

    `after` names the already checked content; without it the source is scanned.
    `interrupted` returns a reason to give up. It is not consulted once replacing
    has begun: a partial import is recorded in `journal`, never submitted.
    Host writers that do not cooperate can still act between two replacements.
    """
    after = scan(source) if after is None else after
    changed = changes(before, after, scopes)
    verify_destination(target, before, after, changed)
    # Next to the worktree: same filesystem, but not part of its git status.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".factory-import-") as staging:
        prepared = {}
        for number, name in enumerate(changed):
            if name in after:
                prepared[name] = Path(staging, str(number))
                copy_exact(source / name, prepared[name], after[name])
                with prepared[name].open("rb") as f:
                    os.fsync(f.fileno())
        verify_destination(target, before, after, changed)
        done = []

        def record(status):
            if journal is not None:
                launcher.atomic_json(journal, {"status": status, "files": changed, "done": done})

        record("started")
        # After the synchronous write above, so that nothing slow separates this from replacing.
        reason = interrupted()
        if reason is not None:
            unrecorded = ""
            try:
                record("cancelled")
            except OSError:
                unrecorded = " The journal could not be updated and may still say started."
            raise ImportRefused("Interrupted before import; host worktree unchanged." + unrecorded, reason)
        try:
            for name in changed:
                if name in after:
                    (target / name).parent.mkdir(parents=True, exist_ok=True)
                    os.replace(prepared[name], target / name)
                else:
                    (target / name).unlink()
                done.append(name)
            record("complete")
        except OSError as exc:
            unrecorded = ""
            try:
                record("incomplete")
            except OSError:
                unrecorded = " The journal could not be updated and may still say started."
            raise ImportRefused("Import did not finish; compare every file with the frozen copies." + unrecorded,
                                "import_incomplete") from exc
    return changed


class EgressChanged(FactoryError):
    """Worker was removed unstarted because its approved egress changed."""


class MembersChanged(FactoryError):
    """Inconclusive reading: a member started or finished meanwhile. Not a violation."""


class DockerCLI:
    def __init__(self):
        self.executable = shutil.which("docker")
        if not self.executable:
            raise FactoryError("Docker CLI unavailable.")
        # Prevent environment-driven remote daemon or arbitrary host credentials.
        self.env = {k: v for k, v in os.environ.items() if k in
                    {"PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "XDG_RUNTIME_DIR"}}
        self.prefix = [self.executable, "--host", "unix:///var/run/docker.sock"]

    def call(self, *args, timeout=20):
        try:
            # Own session: Ctrl-C or a closed terminal must not cut off a stop or remove.
            p = subprocess.run([*self.prefix, *args], env=self.env, capture_output=True,
                               timeout=timeout, check=False, start_new_session=True)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FactoryError("Docker command unavailable or timed out.") from exc
        if p.returncode:
            raise FactoryError("Docker " + args[0] + " failed.")
        return p.stdout.decode("utf-8").strip()

    def inspect(self, kind, name, timeout=20):
        value = json.loads(self.call(kind, "inspect", name, timeout=timeout))
        if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
            raise FactoryError("Unexpected Docker inspect response.")
        return value[0]


def seccomp_option():
    """Never fall back to unconfined, and refuse a profile edited without review."""
    if digest(SECCOMP, regular(SECCOMP))[0] != SECCOMP_SHA256:
        raise FactoryError("Worker seccomp profile differs from the reviewed version.")
    return ["--security-opt", "seccomp=" + str(SECCOMP)]


def mount(kind, source, target, readonly=False):
    if "," in str(source) or any(c in str(source) for c in "\r\n\0"):
        raise FactoryError("Unsupported mount source path.")
    return ["--mount", f"type={kind},source={source},target={target}" + (",readonly" if readonly else "")]


class DockerAdapter(launcher.Adapter):
    def __init__(self, backend, provider):
        self.backend = backend
        self.provider = provider
        self.reason = ""

    def authenticate(self, cwd, timeout):
        # Real subscription auth is performed inside the container with that
        # provider's dedicated volume. Host CLI/account are never consulted.
        try:
            self.backend.check_egress()
            self.backend.check_volume(self.provider)
            return True
        except (FactoryError, ValueError, OSError) as exc:
            self.reason = "Docker environment check failed, not the login: " + str(exc)
            return False

    def result(self, directory):
        if self.provider == "codex":
            # The exchange mount is worker-controlled; reject links before read.
            regular(directory / "exchange" / "result.json")
            return launcher.result_value(scheduler.read_json(directory / "exchange" / "result.json",
                                                               launcher.MAX_RESULT))
        return super().result(directory)


class DockerWorker(launcher.Worker):
    def __init__(self, claim, adapter, directory, process, deadline, backend, container, baseline, egress=None):
        super().__init__(claim, adapter, directory, process, deadline)
        self.egress = egress
        self.next_check = 0
        self.backend = backend
        self.container = container
        self.baseline = baseline
        self.removed = False
        self.exit_code = None
        self.after = None
        self.check = None

    def terminate(self):
        if self.check is not None:
            self.check.stop()
        if self.removed:
            return
        try:
            # Stop the actual container, not just the attached Docker client.
            info = self.backend.inspect_owned(self.container, self.directory)
            forced_stop = info["State"]["Running"]
            if forced_stop:
                self.backend.cli.call("stop", "--time", "2", self.container, timeout=15)
            info = self.backend.inspect_owned(self.container, self.directory)
            state = info["State"]
            if state["Running"] or state["Status"] not in ("exited", "created", "dead"):
                raise FactoryError("Container termination not confirmed.")
            self.exit_code = None if forced_stop else state["ExitCode"]
            super().terminate()
            self.backend.cli.call("rm", self.container)
            self.removed = True
            self.backend.workers.discard(self.container)
        except (FactoryError, OSError, subprocess.TimeoutExpired, KeyError, ValueError) as exc:
            raise launcher.RecoveryRequired("Docker container state uncertain; retain lease and inspect private receipt.") from exc

    def poll(self, folder, batch_deadline):
        if self.check is not None:
            result = self.check.poll()
            # The container is gone; its own time limit no longer applies, the batch limit does.
            if launcher.stopped(folder, self.claim["id"]):
                return "stopped"
            return "timed_out" if time.monotonic() >= batch_deadline else result
        result = super().poll(folder, batch_deadline)
        # Docker client can exit independently of its container. Actual
        # container exit is rechecked before collecting a successful result.
        # Detection only: changes outside this coordinator cannot be prevented.
        if result == "exited" or (result is None and time.monotonic() >= self.next_check):
            self.next_check = time.monotonic() + EGRESS_CHECK_SECONDS
            limit = min(self.deadline, batch_deadline)
            matches = self.backend.egress_matches(self.egress, limit)
            # The check takes time: a stop or deadline reached meanwhile wins.
            result = super().poll(folder, batch_deadline)
            if not matches and result not in ("stopped", "timed_out"):
                return "egress_changed"
        return result


class DockerBackend:
    def __init__(self, settings, cli=None):
        self.settings = config(settings)
        self.cli = cli or DockerCLI()
        image = self.cli.inspect("image", self.settings["image"])
        if image.get("Id") != self.settings["image"] or image.get("Config", {}).get("Volumes"):
            raise FactoryError("Unexpected image ID or implicit image volume.")
        self.image_env = image["Config"].get("Env") or []
        self.workers = set()  # exact IDs created by this supervisor
        self.check_egress()

    def inspect(self, kind, name, limit=None):
        """Inspect within the caller's remaining time, so a check cannot outlive a deadline."""
        remaining = 20 if limit is None else min(20, limit - time.monotonic())
        if remaining <= 0:
            raise FactoryError("No time left to verify the worker network.")
        return self.cli.inspect(kind, name, timeout=remaining)

    def check_networks(self, limit=None):
        found = []
        for key, internal in (("network", True), ("outbound", False)):
            network = self.inspect("network", self.settings[key], limit)
            if (network.get("Name") != self.settings[key] or network.get("Driver") != "bridge"
                    or (network.get("Labels") or {}).get("factory.namespace") != self.settings["namespace"]):
                raise FactoryError("Dedicated labelled bridge network not found.")
            # An internal network has no route out except through the proxy.
            if network.get("Internal") is not internal:
                raise FactoryError("Worker network must be internal and outbound network must not be.")
            # Without isolated mode the bridge keeps a host address reachable by workers.
            if internal and ((network.get("Options") or {}).get(ISOLATED) != "isolated"
                             or network.get("EnableIPv6") is not False):
                raise FactoryError("Worker network requires isolated IPv4 gateway mode and no IPv6.")
            found.append(network)
        return found

    def proxy_name(self):
        return "factory-" + self.settings["namespace"] + "-egress"

    def proxy_command(self):
        command = ["/opt/factory/factory_egress_proxy.py", "--listen", PROXY_ALIAS, "--port", str(PROXY_PORT)]
        for host in sorted(self.settings["egress_hosts"]):
            command += ["--allow", host]
        return command

    def check_egress(self, limit=None):
        """Refuse to run workers unless the approved proxy is their only way out.

        Returns the identity to compare while a worker runs. A container may
        start or finish between two reads; only such an inconclusive reading is
        repeated once in full. An observed violation is final and never re-read.
        """
        try:
            return self.check_egress_once(limit)
        except MembersChanged:
            return self.check_egress_once(limit)

    def check_egress_once(self, limit):
        internal, outbound = self.check_networks(limit)
        info = self.inspect("container", self.proxy_name(), limit)
        state = info.get("State") or {}
        actual = info.get("Config") or {}
        networks = (info.get("NetworkSettings") or {}).get("Networks") or {}
        aliased = {name for name, value in networks.items() if PROXY_ALIAS in (value.get("Aliases") or [])}
        if (info.get("Name") != "/" + self.proxy_name() or state.get("Status") != "running"
                or state.get("Running") is not True or any(state.get(k) is not False for k in ("Paused", "Restarting", "Dead"))
                or info.get("Image") != self.settings["image"]
                or (actual.get("Labels") or {}).get("factory.egress") != self.settings["namespace"]
                or actual.get("Entrypoint") != ["/usr/bin/python3"]
                or actual.get("Cmd") != self.proxy_command()
                or set(networks) != {self.settings["network"], self.settings["outbound"]}
                or aliased != {self.settings["network"]}
                or info.get("Mounts") or (info.get("HostConfig") or {}).get("PortBindings")):
            raise FactoryError("Running egress proxy does not match the approved configuration.")
        host = info.get("HostConfig") or {}
        if (host.get("ReadonlyRootfs") is not True or host.get("Privileged") is not False
                or host.get("CapDrop") != ["ALL"] or host.get("CapAdd") or host.get("Devices")
                or host.get("SecurityOpt") != ["no-new-privileges"] or host.get("PidMode")
                # Unapproved name resolution or environment could redirect approved hosts.
                or any(k not in host or host[k] for k in ("ExtraHosts", "Dns", "DnsSearch", "DnsOptions", "Links"))
                or sorted(actual.get("Env") or []) != sorted(self.image_env)
                or host.get("NetworkMode") != self.settings["outbound"]
                or actual.get("User") != f"{os.getuid()}:{os.getgid()}"):
            raise FactoryError("Egress proxy container is not hardened as created by this tool.")
        self.check_members(internal, info.get("Id"), limit)
        return (info["Id"], state.get("StartedAt"), internal.get("Id"), outbound.get("Id"))

    def check_members(self, network, proxy, limit=None):
        """Only the proxy and this supervisor's own workers, each on this one network."""
        name = self.settings["network"]
        members = network.get("Containers") or {}
        if proxy not in members:
            raise FactoryError("Egress proxy is not attached to the worker network.")
        # Decided from the list alone, before any inspect can fail or be repeated.
        if self.workers is not None and set(members) - {proxy} - self.workers:
            raise FactoryError("Unregistered container on the worker network.")
        for cid in sorted((set(members) | (self.workers or set())) - {proxy}):
            try:
                info = self.inspect("container", cid, limit)
            except FactoryError as exc:
                raise MembersChanged("Member of the worker network cannot be inspected.") from exc
            label = ((info.get("Config") or {}).get("Labels") or {}).get("factory.container")
            # Operator commands run outside the supervisor and know members by label
            # only: informative, not proof. A supervisor accepts exact IDs, no probes.
            networks = (info.get("NetworkSettings") or {}).get("Networks") or {}
            if info.get("Id") != cid or (self.workers is None and not label):
                raise FactoryError("Unexpected container on the worker network.")
            if set(networks) != {name} or PROXY_ALIAS in (networks[name].get("Aliases") or []):
                raise FactoryError("Worker must use only the approved internal network.")
            if (info.get("State") or {}).get("Running") is not False:
                actual = networks[name].get("NetworkID")
                if actual and actual != network.get("Id"):
                    raise FactoryError("Worker uses another network of the same name.")
                if not actual or cid not in members:
                    raise MembersChanged("Running worker is not listed on the approved network.")

    def egress_matches(self, expected, limit=None):
        try:
            return expected is not None and self.check_egress(limit) == expected
        except (FactoryError, OSError, ValueError, KeyError):
            return False

    def volume(self, provider):
        if provider not in ("claude", "codex"):
            raise FactoryError("Unknown provider.")
        return "factory-" + self.settings["namespace"] + "-" + provider

    def check_volume(self, provider):
        name = self.volume(provider)
        volume = self.cli.inspect("volume", name)
        labels = volume.get("Labels") or {}
        if (volume.get("Name") != name or volume.get("Driver") != "local" or volume.get("Options")
                or labels.get("factory.namespace") != self.settings["namespace"]
                or labels.get("factory.provider") != provider):
            raise FactoryError("Expected a dedicated labelled local volume, not a host-bound volume.")
        if self.cli.call("ps", "-aq", "--filter", "volume=" + name):
            raise FactoryError("Provider volume already in use.")

    def adapter(self, provider):
        return DockerAdapter(self, provider)

    def available(self, provider, active):
        # One container per provider volume (auth/session state); different
        # providers can run in parallel. Use a distinct namespace per factory.
        return not any(w.claim["provider"] == provider for w in active.values())

    def create_args(self, directory, provider, name):
        workspace = directory / "workspace"
        exchange = directory / "exchange"
        args = ["create", "--name", name, "--label", "factory.container=" + name,
                "--pull", "never", "--interactive", "--init", "--read-only",
                "--user", f"{os.getuid()}:{os.getgid()}", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges",
                *seccomp_option(), "--pids-limit", "256",
                "--memory", "4g", "--memory-swap", "4g", "--cpus", "2",
                "--network", self.settings["network"], "--log-driver", "none",
                "--no-healthcheck", "--restart", "no",
                "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m",
                "--workdir", "/workspace", "--env", "HOME=/home/factory",
                "--env", "CODEX_HOME=/home/factory/.codex", "--env", "DISABLE_UPDATES=1",
                "--env", "FACTORY_EGRESS_PROXY=" + PROXY_URL,
                "--entrypoint", "/usr/bin/python3"]
        args += mount("bind", workspace, "/workspace")
        args += mount("bind", exchange, "/exchange")
        args += mount("volume", self.volume(provider), "/home/factory")
        for path in sorted(workspace.rglob("*")):
            relative = path.relative_to(workspace)
            if (len(relative.parts) == 1 and path.name in POLICY_DIRS) or path.name in POLICY_FILES:
                # Root policy dirs are mounted readonly wholesale. Avoid nested
                # redundant mounts within them.
                if len(relative.parts) > 1 and relative.parts[0] in POLICY_DIRS:
                    continue
                args += mount("bind", path, "/workspace/" + relative.as_posix(), True)
        return args + [self.settings["image"], "/opt/factory/factory_container_worker.py", provider]

    def inspect_owned(self, cid, directory):
        if not CONTAINER_ID.fullmatch(cid):
            raise FactoryError("Invalid container ID.")
        info = self.cli.inspect("container", cid)
        receipt = scheduler.read_json(directory / "container.json", 16384)
        if (info.get("Id") != cid or info.get("Name") != "/" + receipt["name"]
                or info.get("Config", {}).get("Labels", {}).get("factory.container") != receipt["name"]):
            raise FactoryError("Container ownership mismatch.")
        return info

    def start(self, claim, task, item, adapter, folder, deadline, should_stop=None):
        directory = folder / claim["id"]
        directory.mkdir(mode=0o700)
        baseline = export_snapshot(Path(claim["worktree"]), directory / "workspace")
        exchange = directory / "exchange"
        exchange.mkdir(mode=0o700)
        (exchange / "schema.json").write_text(json.dumps(launcher.SCHEMA), encoding="utf-8")
        name = "factory-" + self.settings["namespace"][:20] + "-" + folder.name[:12] + "-" + claim["id"].lower()
        args = self.create_args(directory, adapter.provider, name)
        if should_stop is not None and should_stop():
            raise FactoryError("Worker start cancelled before container creation.")
        egress = self.check_egress(deadline)
        if time.monotonic() >= deadline or (should_stop is not None and should_stop()):
            raise FactoryError("Worker start cancelled before container creation.")
        launcher.atomic_json(directory / "container.json", {"name": name, "id": None, "status": "creating"})
        # From create intent onward uncertainty retains lease; never assume a
        # Docker command timeout implies the daemon did not create a container.
        try:
            cid = self.cli.call(*args)
            if not CONTAINER_ID.fullmatch(cid):
                raise FactoryError("Unexpected Docker create receipt.")
            self.workers.add(cid)
            launcher.atomic_json(directory / "container.json", {"name": name, "id": cid, "status": "created"})
            self.inspect_owned(cid, directory)
            def closed():
                return time.monotonic() >= deadline or (should_stop is not None and should_stop())
            # The check takes time, so look for a stop or deadline before and after it.
            stopping = closed()
            changed = not stopping and not self.egress_matches(egress, deadline)
            stopping = stopping or closed()
            if stopping or changed:
                # Container exists but has never started. Verify its current state and
                # remove exact ID before telling scheduler the launch was cancelled.
                info = self.inspect_owned(cid, directory)
                if info["State"]["Running"] or info["State"]["Status"] != "created":
                    raise FactoryError("Container unexpectedly active before start.")
                self.cli.call("rm", cid)
                self.workers.discard(cid)
                launcher.atomic_json(directory / "container.json", {"name": name, "id": cid, "status":
                                     "cancelled_before_start" if stopping else "egress_changed_before_start"})
                if stopping:
                    return None
                raise EgressChanged("Egress configuration changed before worker start.")
            with tempfile.TemporaryFile() as inp, (directory / "stdout.log").open("xb") as out, (directory / "stderr.log").open("xb") as err:
                inp.write(launcher.prompt(claim, task, item).encode("utf-8"))
                inp.seek(0)
                process = subprocess.Popen([*self.cli.prefix, "start", "-ai", cid], env=self.cli.env,
                                           stdin=inp, stdout=out, stderr=err, start_new_session=True)
            return DockerWorker(claim, adapter, directory, process, deadline, self, cid, baseline, egress)
        except EgressChanged:
            raise  # container confirmed removed; reported as rejected, not as an operator stop
        except (FactoryError, OSError, ValueError) as exc:
            raise launcher.RecoveryRequired("Docker creation/start uncertain; retain lease and inspect container receipt.") from exc

    def begin_check(self, worker, scopes):
        """Freeze the finished result and start checking it; poll() reports the outcome."""
        if not worker.removed or worker.exit_code != 0:
            raise FactoryError("Docker worker did not exit successfully and terminate.")
        workspace, host = worker.directory / "workspace", Path(worker.claim["worktree"])
        after = scan(workspace)
        changed = changes(worker.baseline, after, scopes)
        folder = worker.directory / "import"
        stage_changes(workspace, host, worker.baseline, after, changed, folder)
        worker.after = after
        worker.check = honesty.Check(folder / "after", folder / "before", [n for n in changed if n in after], worker.directory)

    def collect(self, worker, root, state, interrupted):
        if not worker.removed or worker.exit_code != 0:
            raise FactoryError("Docker worker did not exit successfully and terminate.")
        task, record = scheduler.running_record(state, worker.claim["id"], worker.claim["lease"])
        if wt.verify_checkout(Path(state["repo"]), root, task["id"], task["base"]) != record["head"]:
            raise FactoryError("Host checkpoint changed during Docker execution.")
        if worker.check is None or worker.check.poll() != "checked":
            raise honesty.HonestyRejected("Result was not checked.", honesty.UNAVAILABLE)
        # The workspace must still be what was checked; the import reads the frozen copy.
        if scan(worker.directory / "workspace") != worker.after:
            raise FactoryError("Worker result changed after it was checked.")
        apply_snapshot(worker.directory / "import" / "after", Path(worker.claim["worktree"]),
                       worker.baseline, task["paths"], worker.after, interrupted, worker.directory / "import.json")
        return worker.check.note()
