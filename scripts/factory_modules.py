"""Opt-in Factory module catalog, resolver, selective installer and CLI dispatcher.

The configuration/lock are operator-controlled, not a sandbox or approval.
No network, plugin imports, package installation, credentials or service starts
while configuring/installing. Existing standalone scripts remain compatible.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys

SCHEMA = 1
MAX_CONFIG = 128 * 1024
MAX_FILE = 2 * 1024 * 1024
SOURCE = Path(__file__).resolve().parents[1]


class ModuleError(RuntimeError):
    pass


# Built-in, reviewed catalog only. No paths, executable names or URLs from config.
CATALOG = {
    "core": {
        "phase": 0, "requires": [], "commands": {},
        "files": ["scripts/factory_modules.py", "scripts/factory_common.py", "scripts/factory_worktree.py",
                  "docs/factory/README.md", "docs/factory/modules.md", "templates/factory/modules.example.yaml"],
        "description": "Shared private state, policy checks and Module Manager; original project Skills stay separate.",
        "requirements": ["Python 3.10+", "Linux/WSL2"],
    },
    "agent_bridge": {
        "phase": 1, "requires": ["core"],
        "commands": {"review": "scripts/agent_bridge.py", "review-queue": "scripts/factory_queue.py"},
        "files": ["scripts/agent_bridge.py", "scripts/factory_queue.py"],
        "description": "Subscription-authenticated delegated review and bounded review queue.",
        "requirements": ["Codex CLI", "ChatGPT subscription login"],
    },
    "worktree_manager": {
        "phase": 2, "requires": ["core"],
        "commands": {"worktrees": "scripts/factory_scheduler.py"},
        "files": ["scripts/factory_scheduler.py", "docs/factory/worktrees.md"],
        "description": "Scoped feature worktrees, dependency locks and durable gate state.",
        "requirements": ["Git", "approved repository and manifest"],
    },
    "worker_launcher": {
        "phase": 3, "requires": ["agent_bridge", "worktree_manager"],
        "commands": {"worker": "scripts/factory_launcher.py"},
        "files": ["scripts/factory_launcher.py", "docs/factory/launcher.md"],
        "description": "Bounded worker start, status and stop; native or separately enabled Docker.",
        "requirements": ["operator-approved isolation", "provider subscription login"],
    },
    "docker_backend": {
        "phase": 4, "requires": ["worker_launcher"],
        "commands": {"docker-smoke": "scripts/factory_docker_smoke.py", "docker-egress": "scripts/factory_egress.py"},
        "files": ["scripts/factory_docker.py", "scripts/factory_docker_smoke.py", "scripts/factory_container_worker.py",
                  "scripts/factory_egress.py", "scripts/factory_egress_proxy.py", "scripts/factory_claude_probe.py",
                  "scripts/factory_honesty.py", ".claude/hooks/honesty_check.py",
                  "docker/factory/Dockerfile", "docker/factory/Dockerfile.dockerignore",
                  "docker/factory/seccomp.json", "docs/factory/docker.md"],
        "description": "Disposable tracked-file snapshots and optional Docker worker backend.",
        "requirements": ["Docker Linux daemon", "restricted egress", "live smoke and provider acceptance"],
    },
    "nightly_scheduler": {
        "phase": 5, "requires": ["docker_backend"],
        "commands": {"nightly": "scripts/factory_nightly.py"},
        "files": ["scripts/factory_nightly.py", "docs/factory/nightly.md", "templates/factory/nightly-schedule.example.json",
                  "templates/factory/systemd/factory-nightly@.service", "templates/factory/systemd/factory-nightly@.timer"],
        "description": "Time-limited operator-armed nightly runs; no timer installed.",
        "requirements": ["completed Docker acceptance", "operator schedule approval"],
    },
    "multimedia_manager": {
        "phase": 6, "requires": ["worktree_manager", "agent_bridge"],
        "commands": {"assets": "scripts/factory_assets.py", "image-check": "scripts/image_asset_check.py",
                     "audio-check": "scripts/audio_asset_check.py", "model-check": "scripts/model_asset_check.py"},
        "files": ["scripts/factory_assets.py", "scripts/factory_generate.py", "scripts/image_asset_check.py",
                  "scripts/audio_asset_check.py", "scripts/model_asset_check.py",
                  "docs/factory/assets.md", "docs/factory/audio.md", "templates/factory/assets.example.json"],
        "description": "Generates images, sound and 3D models with approved generators, checks them and adds them to a work branch.",
        "requirements": ["Codex CLI, a local ComfyUI or a Tripo API key", "operator-approved asset manifest"],
    },
    "release_manager": {
        "phase": 7, "requires": ["core"],
        "commands": {"release": "scripts/factory_release.py"},
        "files": ["scripts/factory_release.py", "docs/factory/release.md", "templates/factory/release-plan.example.json",
                  "templates/factory/release-guard.sh"],
        "description": "Independent internal mobile distribution; human production promotion handoff.",
        "requirements": ["trusted release runner", "approved tag and workflow", "Codemagic account for dispatch"],
    },
    "deployment_manager": {
        "phase": 8, "requires": ["core"],
        "commands": {"deploy": "scripts/factory_deployment.py", "compose-deploy": "scripts/factory_compose_deploy.py"},
        "files": ["scripts/factory_deployment.py", "scripts/factory_compose_deploy.py", "docs/factory/deployment.md",
                  "templates/factory/deployment-plan.example.json", "templates/factory/deployment-host.example.json",
                  "templates/factory/factory-deploy-staging.example.yml"],
        "description": "GitHub Actions staging dispatch, pinned OCI image, single-service Compose rollback, manual production handoff.",
        "requirements": ["trusted independent deployment runner", "GitHub Actions REST API 2026-03-10", "pre-provisioned host and Docker healthcheck"],
    },
    "infrastructure_manager": {
        "phase": 9, "requires": ["core"],
        "commands": {"infra": "scripts/factory_infrastructure.py"},
        "files": ["scripts/factory_infrastructure.py", "docs/factory/infrastructure.md",
                  "templates/factory/infrastructure-terraform.example.json", "templates/factory/infrastructure-ansible.example.json",
                  "templates/factory/cloudflare-staging.example.tf", "templates/factory/ansible-staging.example.yml",
                  "templates/factory/ansible-inventory.example.ini"],
        "description": "Staging-only saved IaC plan approval and apply; Ansible simulation only.",
        "requirements": ["trusted operator IaC runner", "pinned Terraform/OpenTofu or Ansible", "separate staging account/state"],
    },
    "operations_manager": {
        "phase": 10, "requires": ["core"],
        "commands": {"ops": "scripts/factory_operations.py"},
        "files": ["scripts/factory_operations.py", "docs/factory/operations.md",
                  "templates/factory/operations.example.json", "templates/factory/operations-observation.example.json",
                  "templates/factory/systemd/factory-ops@.service", "templates/factory/systemd/factory-ops@.timer"],
        "description": "Read-only UptimeRobot and normalized signals, deduplicated incident ledger, unapproved repair candidates.",
        "requirements": ["trusted monitoring controller", "optional UptimeRobot read-only key", "operator-approved check mapping"],
    },
    "control_center": {
        "phase": 11, "requires": ["core"],
        "commands": {"control": "scripts/factory_control_center.py"},
        "files": ["scripts/factory_control_center.py", "web/factory/index.html", "web/factory/style.css",
                  "web/factory/app.js", "docs/factory/control-center.md", "templates/factory/control-center.example.json"],
        "description": "Local authenticated read-only dashboard and module config planning/download.",
        "requirements": ["trusted local operator", "browser", "private state files"],
    },
}
PROFILES = {
    "minimal": [],
    "review": ["agent_bridge"],
    "development": ["docker_backend"],
    "nightly": ["nightly_scheduler"],
    "multimedia": ["multimedia_manager"],
    "release": ["release_manager"],
    "deployment": ["deployment_manager"],
    "infrastructure": ["infrastructure_manager"],
    "operations": ["operations_manager"],
    "control_center": ["control_center"],
    "web_service": ["nightly_scheduler", "deployment_manager"],
    "mobile_game": ["nightly_scheduler", "multimedia_manager", "release_manager"],
    "full": [name for name in CATALOG if name != "core"],
}


def names(items):
    if not isinstance(items, list) or any(not isinstance(n, str) or n not in CATALOG for n in items):
        raise ModuleError("Unknown module or invalid module list.")
    if len(set(items)) != len(items):
        raise ModuleError("Duplicate module.")
    return items


def resolve(config):
    if not isinstance(config, dict) or set(config) != {"schema", "modules", "disabled"} or type(config["schema"]) is not int or config["schema"] != SCHEMA:
        raise ModuleError("Unsupported factory.yaml schema; use JSON syntax (YAML 1.2 subset).")
    requested, disabled = names(config["modules"]), set(names(config["disabled"]))
    enabled, visiting = set(), set()

    def visit(name):
        if name in disabled:
            raise ModuleError(f"Required module explicitly disabled: {name}.")
        if name in visiting:
            raise ModuleError("Module dependency cycle.")
        if name in enabled:
            return
        visiting.add(name)
        for dep in CATALOG[name]["requires"]:
            visit(dep)
        visiting.remove(name)
        enabled.add(name)

    for name in ["core", *requested]:
        visit(name)
    ordered = [name for name in CATALOG if name in enabled]
    files, commands = [], {}
    for name in ordered:
        item = CATALOG[name]
        for path in item["files"]:
            if path in files:
                raise ModuleError("File ownership conflict in catalog.")
            files.append(path)
        for cmd, path in item["commands"].items():
            if cmd in commands or path not in item["files"]:
                raise ModuleError("Invalid command ownership in catalog.")
            commands[cmd] = {"module": name, "path": path}
    return {"schema": SCHEMA, "requested": requested, "disabled": [n for n in CATALOG if n in disabled],
            "enabled": ordered, "added_dependencies": [n for n in ordered if n not in requested],
            "files": sorted(files), "commands": commands}


def configuration(profile, extra, disabled):
    # Explicit --disable removes profile choices, but required dependencies are
    # never silently disabled; explicit enable+disable is an error.
    names(extra); names(disabled)
    if set(extra) & set(disabled):
        raise ModuleError("Module explicitly enabled and disabled.")
    selected = list(dict.fromkeys(n for n in PROFILES[profile] + extra if n not in disabled))
    config = {"schema": SCHEMA, "modules": selected, "disabled": disabled}
    resolve(config)
    return config


def canonical(path, directory=False):
    if not path.is_absolute() or path.resolve() != path:
        raise ModuleError("Use an absolute canonical path without symlinks.")
    if directory and not path.is_dir():
        raise ModuleError("Expected existing directory.")
    return path


def regular(path, limit=MAX_FILE):
    canonical(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
        raise ModuleError("Expected bounded regular file, not linked or special file.")
    with path.open("rb") as f:
        body = f.read(limit + 1)
    if len(body) > limit:
        raise ModuleError("File exceeds size limit.")
    return body


def unique_pairs(pairs):
    output = {}
    for k, v in pairs:
        if k in output:
            raise ModuleError("Duplicate JSON key.")
        output[k] = v
    return output


def read(path, limit=MAX_CONFIG):
    try:
        return json.loads(regular(path, limit), object_pairs_hook=unique_pairs)
    except (ValueError, UnicodeError) as exc:
        raise ModuleError("Invalid JSON configuration/lock.") from exc


def encode(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def new_file(path, body):
    canonical(path.parent, directory=True)
    if not path.is_absolute() or path.resolve() != path:
        raise ModuleError("Output must be absolute canonical path.")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(body)
        out.flush()
        os.fsync(out.fileno())


def install(source, dest, config):
    resolved = resolve(config)
    canonical(source, directory=True); canonical(dest.parent, directory=True); canonical(dest)
    if dest == source or dest.is_relative_to(source) or source.is_relative_to(dest):
        raise ModuleError("Bundle must be disjoint from trusted source checkout.")
    # Read all fixed files before creating anything; missing source fails closed.
    data = {name: regular(source / name) for name in resolved["files"]}
    lock = {"schema": SCHEMA, "config_sha256": digest(encode(config)), "enabled": resolved["enabled"],
            "files": {name: digest(body) for name, body in data.items()}}
    data["factory.yaml"] = encode(config)
    dest.mkdir(mode=0o700)  # exclusive; never replace existing bundle
    for name, body in data.items():
        path = dest / name
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        new_file(path, body)
    # Write last: interrupted copy has no valid lock. Do not delete user files.
    new_file(dest / "module-lock.json", encode(lock))
    verify(dest)
    return lock


def verify(bundle):
    canonical(bundle, directory=True)
    info = bundle.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ModuleError("Bundle must be owner-only (0700).")
    config, lock = read(bundle / "factory.yaml"), read(bundle / "module-lock.json")
    resolved = resolve(config)
    if not isinstance(lock, dict) or set(lock) != {"schema", "config_sha256", "enabled", "files"} or type(lock["schema"]) is not int or lock["schema"] != SCHEMA:
        raise ModuleError("Invalid module lock.")
    if lock["config_sha256"] != digest(encode(config)) or lock["enabled"] != resolved["enabled"] or not isinstance(lock["files"], dict) or set(lock["files"]) != set(resolved["files"]):
        raise ModuleError("Module configuration/lock drift; install a fresh bundle.")
    expected_files = set(resolved["files"]) | {"factory.yaml", "module-lock.json"}
    expected_dirs = {p.as_posix() for name in expected_files for p in Path(name).parents if p != Path(".")}
    found = set()
    def fail_walk(error):
        raise ModuleError("Cannot fully inspect bundle.") from error
    for root, dirs, files in os.walk(bundle, followlinks=False, onerror=fail_walk):
        for name in dirs:
            path = Path(root) / name
            if path.is_symlink() or path.relative_to(bundle).as_posix() not in expected_dirs:
                raise ModuleError("Unexpected bundle directory; keep runtime state outside bundle.")
        for name in files:
            path = Path(root) / name
            rel = path.relative_to(bundle).as_posix()
            if rel not in expected_files:
                raise ModuleError("Unexpected bundle file; keep runtime state outside bundle.")
            if rel in lock["files"] and digest(regular(path)) != lock["files"][rel]:
                raise ModuleError(f"Installed file drift: {rel}.")
            found.add(rel)
    if found != expected_files:
        raise ModuleError("Incomplete module bundle.")
    return resolved


def run(bundle, command, args):
    resolved = verify(bundle)
    if command not in resolved["commands"]:
        raise ModuleError("Unknown or disabled command; install its module first.")
    script = bundle / resolved["commands"][command]["path"]
    args = args[1:] if args[:1] == ["--"] else args
    # No shell, arbitrary executable or path in config. Ignore PYTHONPATH/user
    # site and avoid writing bytecode into immutable bundle. Real operations
    # still require all original authorization flags and credentials.
    # The child does its own cleanup (stopping workers, saving state), so never kill it:
    # it runs in its own session and every stop signal is passed on exactly once.
    waiting, child = [], None

    def forward(number, _):
        if child is None:
            waiting.append(number)
        else:
            child.send_signal(number)

    previous = {}
    try:
        for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            if signal.getsignal(number) != signal.SIG_IGN:
                previous[number] = signal.signal(number, forward)
        child = subprocess.Popen([sys.executable, "-B", "-E", "-s", str(script), *args], start_new_session=True)
        for number in waiting:
            child.send_signal(number)
        return child.wait()
    finally:
        for number, handler in previous.items():
            signal.signal(number, signal.SIG_DFL if handler is None else handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("catalog")
    p = sub.add_parser("configure")
    p.add_argument("--profile", choices=PROFILES, default="minimal")
    p.add_argument("--module", action="append", default=[])
    p.add_argument("--disable", action="append", default=[])
    p.add_argument("--output", type=Path, required=True)
    p = sub.add_parser("plan"); p.add_argument("--config", required=True, type=Path)
    p = sub.add_parser("install"); p.add_argument("--config", required=True, type=Path); p.add_argument("--bundle", required=True, type=Path)
    p = sub.add_parser("verify"); p.add_argument("--bundle", required=True, type=Path)
    p = sub.add_parser("run"); p.add_argument("--bundle", required=True, type=Path); p.add_argument("command"); p.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    try:
        if args.operation == "catalog": output = {"schema": SCHEMA, "modules": CATALOG, "profiles": PROFILES}
        elif args.operation == "configure":
            config = configuration(args.profile, args.module, args.disable)
            new_file(args.output, encode(config)); output = resolve(config)
        elif args.operation == "plan": output = resolve(read(args.config))
        elif args.operation == "install": output = install(SOURCE, args.bundle, read(args.config))
        elif args.operation == "verify": output = verify(args.bundle)
        else: return run(args.bundle, args.command, args.arguments)
        print(json.dumps(output, ensure_ascii=False, indent=2)); return 0
    except (ModuleError, OSError, ValueError, TypeError, KeyError, KeyboardInterrupt) as exc:
        print(f"Module operation refused: {exc}", file=sys.stderr); return 2


if __name__ == "__main__":
    sys.exit(main())
