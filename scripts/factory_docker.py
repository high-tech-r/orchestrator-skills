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

import factory_launcher as launcher
import factory_scheduler as scheduler
import factory_worktree as wt
from factory_worktree import FactoryError

MAX_FILES = 30000
MAX_BYTES = 1024 * 1024 * 1024
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
SAFE_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
POLICY_DIRS = {".claude", ".codex", ".orchestrator", ".github"}
POLICY_FILES = {"AGENTS.md", "CLAUDE.md"}


def config(value):
    if not isinstance(value, dict) or set(value) != {"image", "network", "namespace"}:
        raise FactoryError("Docker config requires image ID, approved network and namespace.")
    if not isinstance(value["image"], str) or not IMAGE_ID.fullmatch(value["image"]):
        raise FactoryError("Use a locally inspected immutable image ID (sha256:...).")
    for key in ("network", "namespace"):
        if not isinstance(value[key], str) or not SAFE_NAME.fullmatch(value[key]):
            raise FactoryError("Invalid Docker network or namespace name.")
    if value["network"] in ("host", "bridge", "none", "default"):
        raise FactoryError("Use a dedicated operator-approved restricted bridge network.")
    if not os.getuid() or not os.getgid():
        raise FactoryError("Run coordinator as a non-root user.")
    return value


def secret_path(name):
    return any(p.startswith(".env") or p in {".ssh", ".aws", ".gnupg", ".git", ".netrc",
                ".npmrc", ".pypirc", "credentials.json", "auth.json", ".credentials.json"} or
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
            relative = wt.path_scope(path.relative_to(root).as_posix())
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
            name = wt.path_scope(name.decode("utf-8"))
        except (ValueError, UnicodeError) as exc:
            raise FactoryError("Invalid tracked file entry.") from exc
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


def changes(before, after, scopes):
    changed = sorted(name for name in before.keys() | after.keys()
                     if before.get(name) != after.get(name))
    for name in changed:
        if wt.protected(name) or not any(wt.within(name, scope) for scope in scopes):
            raise FactoryError("Docker worker changed a path outside the approved scope.")
    return changed


def apply_snapshot(source, target, before, scopes):
    """Validate complete snapshot diff before touching real Git worktree."""
    after = scan(source)
    changed = changes(before, after, scopes)
    if not wt.clean(target):
        raise FactoryError("Host worktree changed during Docker execution.")
    # Verify destinations and original hashes before making any changes.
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
    for name in changed:
        dest = target / name
        if name not in after:
            dest.unlink()
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".factory-import-", delete=False) as f:
            tmp = Path(f.name)
            try:
                with (source / name).open("rb") as inp:
                    shutil.copyfileobj(inp, f)
                f.flush()
                os.fsync(f.fileno())
                tmp.chmod(0o755 if after[name][1] else 0o644)
                os.replace(tmp, dest)
            finally:
                tmp.unlink(missing_ok=True)
    return changed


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
            p = subprocess.run([*self.prefix, *args], env=self.env, capture_output=True,
                               timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise FactoryError("Docker command unavailable or timed out.") from exc
        if p.returncode:
            raise FactoryError("Docker " + args[0] + " failed.")
        return p.stdout.decode("utf-8").strip()

    def inspect(self, kind, name):
        value = json.loads(self.call(kind, "inspect", name))
        if not isinstance(value, list) or len(value) != 1 or not isinstance(value[0], dict):
            raise FactoryError("Unexpected Docker inspect response.")
        return value[0]


def mount(kind, source, target, readonly=False):
    if "," in str(source) or any(c in str(source) for c in "\r\n\0"):
        raise FactoryError("Unsupported mount source path.")
    return ["--mount", f"type={kind},source={source},target={target}" + (",readonly" if readonly else "")]


class DockerAdapter(launcher.Adapter):
    def __init__(self, backend, provider):
        self.backend = backend
        self.provider = provider

    def authenticate(self, cwd, timeout):
        # Real subscription auth is performed inside the container with that
        # provider's dedicated volume. Host CLI/account are never consulted.
        try:
            self.backend.check_volume(self.provider)
            return True
        except (FactoryError, ValueError, OSError):
            return False

    def result(self, directory):
        if self.provider == "codex":
            # The exchange mount is worker-controlled; reject links before read.
            regular(directory / "exchange" / "result.json")
            return launcher.result_value(scheduler.read_json(directory / "exchange" / "result.json",
                                                               launcher.MAX_RESULT))
        return super().result(directory)


class DockerWorker(launcher.Worker):
    def __init__(self, claim, adapter, directory, process, deadline, backend, container, baseline):
        super().__init__(claim, adapter, directory, process, deadline)
        self.backend = backend
        self.container = container
        self.baseline = baseline
        self.removed = False
        self.exit_code = None

    def terminate(self):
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
        except (FactoryError, OSError, subprocess.TimeoutExpired, KeyError, ValueError) as exc:
            raise launcher.RecoveryRequired("Docker container state uncertain; retain lease and inspect private receipt.") from exc

    def poll(self, folder, batch_deadline):
        result = super().poll(folder, batch_deadline)
        # Docker client can exit independently of its container. Actual
        # container exit is rechecked before collecting a successful result.
        return result


class DockerBackend:
    def __init__(self, settings, cli=None):
        self.settings = config(settings)
        self.cli = cli or DockerCLI()
        image = self.cli.inspect("image", self.settings["image"])
        if image.get("Id") != self.settings["image"] or image.get("Config", {}).get("Volumes"):
            raise FactoryError("Unexpected image ID or implicit image volume.")
        network = self.cli.inspect("network", self.settings["network"])
        if network.get("Name") != self.settings["network"] or network.get("Driver") != "bridge":
            raise FactoryError("Dedicated bridge network not found.")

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
                "--security-opt", "no-new-privileges", "--pids-limit", "256",
                "--memory", "4g", "--memory-swap", "4g", "--cpus", "2",
                "--network", self.settings["network"], "--log-driver", "none",
                "--no-healthcheck", "--restart", "no",
                "--tmpfs", "/tmp:rw,nosuid,nodev,size=512m",
                "--workdir", "/workspace", "--env", "HOME=/home/factory",
                "--env", "CODEX_HOME=/home/factory/.codex", "--env", "DISABLE_UPDATES=1",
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
        launcher.atomic_json(directory / "container.json", {"name": name, "id": None, "status": "creating"})
        # From create intent onward uncertainty retains lease; never assume a
        # Docker command timeout implies the daemon did not create a container.
        try:
            cid = self.cli.call(*args)
            if not CONTAINER_ID.fullmatch(cid):
                raise FactoryError("Unexpected Docker create receipt.")
            launcher.atomic_json(directory / "container.json", {"name": name, "id": cid, "status": "created"})
            info = self.inspect_owned(cid, directory)
            if should_stop is not None and should_stop():
                # Container exists but has never started. Verify ownership and
                # remove exact ID before telling scheduler the launch was cancelled.
                if info["State"]["Running"] or info["State"]["Status"] != "created":
                    raise FactoryError("Container unexpectedly active before start.")
                self.cli.call("rm", cid)
                launcher.atomic_json(directory / "container.json",
                                     {"name": name, "id": cid, "status": "cancelled_before_start"})
                return None
            with tempfile.TemporaryFile() as inp, (directory / "stdout.log").open("xb") as out, (directory / "stderr.log").open("xb") as err:
                inp.write(launcher.prompt(claim, task, item).encode("utf-8"))
                inp.seek(0)
                process = subprocess.Popen([*self.cli.prefix, "start", "-ai", cid], env=self.cli.env,
                                           stdin=inp, stdout=out, stderr=err, start_new_session=True)
            return DockerWorker(claim, adapter, directory, process, deadline, self, cid, baseline)
        except (FactoryError, OSError, ValueError) as exc:
            raise launcher.RecoveryRequired("Docker creation/start uncertain; retain lease and inspect container receipt.") from exc

    def collect(self, worker, root, state):
        if not worker.removed or worker.exit_code != 0:
            raise FactoryError("Docker worker did not exit successfully and terminate.")
        task, record = scheduler.running_record(state, worker.claim["id"], worker.claim["lease"])
        if wt.verify_checkout(Path(state["repo"]), root, task["id"], task["base"]) != record["head"]:
            raise FactoryError("Host checkpoint changed during Docker execution.")
        apply_snapshot(worker.directory / "workspace", Path(worker.claim["worktree"]),
                       worker.baseline, task["paths"])
