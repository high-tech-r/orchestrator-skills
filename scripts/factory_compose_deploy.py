"""Trusted single-service staging deployment on a pre-provisioned Docker host.

No provisioning, DB migration, secret retrieval, Docker-socket mounting or
production operation. Run only as a separate trusted deployment principal.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import factory_common as common
import factory_worktree as wt
import factory_deployment as deployment
from factory_worktree import FactoryError


def config(value):
    if not isinstance(value, dict) or set(value) != {"repository", "compose_file", "compose_sha256", "project", "service", "image_repository", "health_seconds", "environment"}:
        raise FactoryError("Invalid host deployment config.")
    deployment.match(value["repository"], r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", "repository")
    deployment.match(value["project"], r"[a-z0-9][a-z0-9_-]{0,63}", "Compose project")
    deployment.match(value["service"], r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", "Compose service")
    deployment.immutable_image(value["image_repository"] + "@sha256:" + "0" * 64)
    if value["environment"] != "staging" or not value["image_repository"].startswith("ghcr.io/" + value["repository"].split("/")[0].lower() + "/"):
        raise FactoryError("Only approved staging image repository is supported.")
    if type(value["health_seconds"]) is not int or not 5 <= value["health_seconds"] <= 300:
        raise FactoryError("Health timeout must be 5–300 seconds.")
    path = Path(value["compose_file"])
    if not path.is_absolute() or path.resolve() != path or not path.is_file():
        raise FactoryError("Use an absolute canonical trusted Compose file.")
    deployment.match(value["compose_sha256"], r"[a-f0-9]{64}", "Compose SHA256")
    if hashlib.sha256(path.read_bytes()).hexdigest() != value["compose_sha256"]:
        raise FactoryError("Compose file digest mismatch.")
    return value


def image_for(cfg, value):
    deployment.immutable_image(value)
    if value.split("@", 1)[0] != cfg["image_repository"]:
        raise FactoryError("Image repository mismatch.")
    return value


class UncertainDocker(FactoryError):
    pass


class Docker:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = ["docker", "--host", "unix:///var/run/docker.sock"]

    def run(self, args, image=None, timeout=120):
        env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "DOCKER_CONFIG", "XDG_CONFIG_HOME"}}
        if image is not None: env["FACTORY_IMAGE"] = image
        try:
            result = subprocess.run([*self.base, *args], env=env, cwd=Path(self.cfg["compose_file"]).parent,
                                    capture_output=True, timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise UncertainDocker("Docker command unavailable/uncertain; inspect host.") from None
        if result.returncode:
            raise FactoryError("Docker command failed; private host inspection required.")
        if len(result.stdout) > 4 * 1024 * 1024:
            raise FactoryError("Docker output too large.")
        return result.stdout.decode("utf-8").strip()

    def compose(self, image, *args):
        config(self.cfg)  # pin root Compose bytes; other referenced files require operator review
        return self.run(["compose", "--project-name", self.cfg["project"], "--file", self.cfg["compose_file"], *args], image)

    def validate(self, image):
        data = json.loads(self.compose(image, "config", "--format", "json"))
        svc = data["services"][self.cfg["service"]]
        if svc.get("image") != image or svc.get("build") or svc.get("scale", 1) != 1 or svc.get("deploy", {}).get("replicas", 1) != 1:
            raise FactoryError("Compose must consume exact FACTORY_IMAGE for one non-build service.")

    def image_id(self, image):
        return deployment.match(self.run(["image", "inspect", "--format", "{{.Id}}", image]), r"sha256:[a-f0-9]{64}", "Docker image ID")

    def pull(self, image, commit):
        self.run(["image", "pull", image], timeout=300)
        revision = self.run(["image", "inspect", "--format", '{{index .Config.Labels "org.opencontainers.image.revision"}}', image])
        source = self.run(["image", "inspect", "--format", '{{index .Config.Labels "org.opencontainers.image.source"}}', image])
        if revision != commit or source != "https://github.com/" + self.cfg["repository"]:
            raise FactoryError("Image source/revision labels do not match reviewed commit.")
        return self.image_id(image)

    def observed(self, image):
        # Only the one service; no env/credential dump. Healthcheck required.
        lines = self.compose(image, "ps", "--all", "--quiet", self.cfg["service"]).splitlines()
        if len(lines) != 1:
            raise FactoryError("Expected exactly one existing service container.")
        cid = deployment.match(lines[0], r"[a-f0-9]{12,64}", "container ID")
        fmt = '{{json .Config.Image}}\t{{json .Image}}\t{{json .State.Running}}\t{{if .State.Health}}{{json .State.Health.Status}}{{else}}null{{end}}'
        fields = self.run(["container", "inspect", "--format", fmt, cid]).split("\t")
        if len(fields) != 4: raise FactoryError("Unexpected container inspection.")
        return tuple(json.loads(v) for v in fields)

    def healthy(self, image, image_id):
        return self.observed(image) == (image, image_id, True, "healthy")

    def wait_healthy(self, image, image_id):
        end = time.monotonic() + self.cfg["health_seconds"]
        while time.monotonic() < end:
            if self.healthy(image, image_id): return
            time.sleep(1)
        raise FactoryError("Service failed exact-image Docker health check.")

    def up(self, image):
        self.compose(image, "up", "--detach", "--no-deps", "--no-build", "--pull", "never", self.cfg["service"])


def init(root, cfg, baseline, docker):
    wt.canonical_dir(root, require_exists=False)
    cfg = config(cfg); image_for(cfg, baseline)
    root.mkdir(mode=0o700)
    docker.validate(baseline)
    if not docker.healthy(baseline, docker.image_id(baseline)):
        raise FactoryError("Require an existing healthy digest-pinned baseline.")
    common.write_state(root, {"schema": 1, "config_fingerprint": deployment.fingerprint(cfg), "current_image": baseline,
                              "phase": "ready", "attempts": [], "last_receipt": None})


def apply(root, state, cfg, candidate, docker):
    if state.get("schema") != 1 or state.get("phase") != "ready" or state.get("config_fingerprint") != deployment.fingerprint(cfg):
        raise FactoryError("Host state not ready or config drift; reconcile manually.")
    if len(state["attempts"]) >= 500 or candidate["deployment_id"] in state["attempts"]:
        raise FactoryError("Duplicate deployment ID or full host ledger; no retry.")
    previous = image_for(cfg, state["current_image"]); desired = image_for(cfg, candidate["image"])
    docker.validate(previous); docker.validate(desired)
    old_id = docker.image_id(previous)
    if not docker.healthy(previous, old_id):
        raise FactoryError("Existing host state/health differs from baseline.")
    result = dict(candidate, previous_image=previous, status="recovery_required")
    if desired == previous:
        raise FactoryError("Candidate is already active; no duplicate deployment.")
    state["attempts"].append(candidate["deployment_id"])
    state["phase"] = "applying"
    state["last_receipt"] = result
    common.write_state(root, state)  # durable intent before effects
    up_attempted = False
    try:
        new_id = docker.pull(desired, candidate["commit"])
        up_attempted = True
        docker.up(desired)
        docker.wait_healthy(desired, new_id)
        state["current_image"] = desired
        result["status"] = "healthy"
        state["phase"] = "ready"
    except UncertainDocker:
        state["phase"] = "recovery_required"  # daemon might still be applying; never race it
        if not up_attempted:
            # Only the download was slow: the service was never touched.
            try:
                if docker.healthy(previous, old_id):
                    result["status"], state["phase"] = "unchanged", "ready"
            except (FactoryError, OSError, ValueError, KeyError, TypeError) as exc:
                print(f"Baseline could not be confirmed: {exc}", file=sys.stderr)
    except (FactoryError, OSError, ValueError, KeyError, TypeError):
        try:
            if up_attempted:
                # Do not pull old image or change DB; old image was checked before mutation.
                docker.up(previous)
                docker.wait_healthy(previous, old_id)
                result["status"] = "rolled_back"
            elif docker.healthy(previous, old_id):
                result["status"] = "unchanged"
            else:
                raise FactoryError("Baseline no longer healthy.")
            state["phase"] = "ready"
        except (FactoryError, OSError, ValueError, KeyError, TypeError):
            state["phase"] = "recovery_required"
    common.write_state(root, state)
    return result


def reconcile(root, state, cfg, image, evidence, docker):
    """Operator inspected the host: record which of the two known images really runs."""
    if state.get("schema") != 1 or state.get("phase") not in ("applying", "recovery_required") or state.get("config_fingerprint") != deployment.fingerprint(cfg):
        raise FactoryError("Nothing to reconcile, or config drift.")
    common.nonempty(evidence)
    result = state["last_receipt"]
    if image not in (result["previous_image"], result["image"]):
        raise FactoryError("Only the previous or the attempted image can be reconciled.")
    if not docker.healthy(image, docker.image_id(image)):
        raise FactoryError("That image is not running and healthy; nothing recorded.")
    result.update(status="reconciled", observed_image=image, evidence=evidence)
    state["current_image"], state["phase"] = image, "ready"
    common.write_state(root, state)
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True); p.add_argument("--config", type=Path, required=True)
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("init"); a.add_argument("--image", required=True); a.add_argument("--operator-confirmation", action="store_true", required=True)
    a = sub.add_parser("apply"); a.add_argument("--id", required=True); a.add_argument("--image", required=True); a.add_argument("--commit", required=True); a.add_argument("--run-id", type=int, required=True); a.add_argument("--operator-confirmation", action="store_true", required=True)
    a = sub.add_parser("reconcile", help="After inspecting the host: no Docker operation is still running."); a.add_argument("--image", required=True); a.add_argument("--evidence", required=True); a.add_argument("--operator-confirmation", action="store_true", required=True)
    sub.add_parser("report")
    args = p.parse_args(argv)
    try:
        cfg = config(common.read_json(args.config, 16384)); docker = Docker(cfg)
        if args.command == "init": init(args.root, cfg, args.image, docker); return 0
        with common.launcher_lock(args.root):
            state = common.read_json(args.root / "state.json")
            if args.command == "report": print(json.dumps(state, ensure_ascii=False)); return 0
            if args.command == "reconcile":
                print(json.dumps(reconcile(args.root, state, cfg, image_for(cfg, args.image), args.evidence, docker), ensure_ascii=False)); return 0
            candidate = {"deployment_id": deployment.identifier(args.id), "environment": "staging", "image": image_for(cfg, args.image),
                         "commit": deployment.match(args.commit, r"[a-f0-9]{40}", "commit"), "run_id": deployment.run_id(args.run_id)}
            result = apply(args.root, state, cfg, candidate, docker)
            print(json.dumps(result, ensure_ascii=False)); return 0 if result["status"] == "healthy" else 2
    except (FactoryError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"Host deployment refused: {exc}", file=sys.stderr); return 2


if __name__ == "__main__": sys.exit(main())
