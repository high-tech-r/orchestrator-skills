"""Durable, opt-in feature coordinator; schedules worktrees, not agent processes.

The coordinator alone updates this state. It requires a trusted local operator,
not agent-generated approval claims. Never merges, pushes or starts a worker.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
from typing import Any, Iterator

import factory_worktree as wt
from factory_worktree import FactoryError

MAX_TASKS = 50
MAX_STATE_BYTES = 2 * 1024 * 1024
STATES = {"pending", "provisioning", "running", "blocked", "submitted",
          "accepted", "provision_failed"}
LOCKING = {"provisioning", "running", "blocked", "submitted", "provision_failed"}


def nonempty(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 1000:
        raise FactoryError("Evidence/reason must be nonempty and at most 1000 characters.")
    return value


def unique_list(value: Any, validator, max_items: int) -> list[str]:
    if not isinstance(value, list) or len(value) > max_items:
        raise FactoryError("Invalid list.")
    validated = [validator(item) for item in value]
    if len(set(validated)) != len(validated):
        raise FactoryError("Duplicate list item.")
    return validated


def resource(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", value):
        raise FactoryError("Invalid resource lock name.")
    return value


def validate_manifest(data: Any) -> dict:
    if not isinstance(data, dict) or set(data) != {"max_parallel", "tasks"}:
        raise FactoryError("Manifest must contain max_parallel and tasks.")
    if type(data["max_parallel"]) is not int or not 1 <= data["max_parallel"] <= 8:
        raise FactoryError("Max parallel must be 1–8.")
    if not isinstance(data["tasks"], list) or not 1 <= len(data["tasks"]) <= MAX_TASKS:
        raise FactoryError("Invalid task count.")
    seen: set[str] = set()
    for task in data["tasks"]:
        required = {"id", "base", "tier", "provider", "depends_on", "paths", "resources", "gate1_evidence"}
        if not isinstance(task, dict) or set(task) not in (required, required | {"kind"}):
            raise FactoryError("Invalid task fields.")
        task_id = wt.feature_id(task["id"])
        if task_id in seen:
            raise FactoryError("Duplicate feature id.")
        wt.commit_id(task["base"])
        if task["tier"] not in ("S", "A", "B", "C", "D"):
            raise FactoryError("Unknown tier.")
        kind = task.get("kind", "implementation")
        if kind not in ("implementation", "asset"):
            raise FactoryError("Unknown feature kind.")
        if task["provider"] not in (("chatgpt",) if kind == "asset" else ("claude", "codex")):
            raise FactoryError("Unknown provider for feature kind.")
        deps = unique_list(task["depends_on"], wt.feature_id, MAX_TASKS)
        if not set(deps) <= seen:
            raise FactoryError("Dependencies must point to earlier distinct tasks.")
        scopes = unique_list(task["paths"], wt.path_scope, 50)
        if not scopes or any(wt.protected(scope) for scope in scopes):
            raise FactoryError("Missing or protected path scope.")
        unique_list(task["resources"], resource, 20)
        nonempty(task["gate1_evidence"])
        seen.add(task_id)
    return data


def read_json(path: Path, limit: int = MAX_STATE_BYTES) -> Any:
    if path.is_symlink() or not path.is_file():
        raise FactoryError("Expected a real regular file.")
    with path.open("rb") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise FactoryError("JSON file too large.")
    try:
        return json.loads(data)
    except (ValueError, UnicodeError) as exc:
        raise FactoryError("Invalid JSON.") from exc


def write_state(root: Path, state: dict) -> None:
    payload = json.dumps(state, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    if len(payload) > MAX_STATE_BYTES:
        raise FactoryError("State size limit reached; archive and start a new batch.")
    target = root / "state.json"
    if target.is_symlink():
        raise FactoryError("State file is a symlink.")
    with tempfile.NamedTemporaryFile(dir=root, prefix=".state-", delete=False) as file:
        name = Path(file.name)
        try:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
            os.replace(name, target)
        finally:
            if name.exists():
                name.unlink()
    fd = os.open(root, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def validate_state(state: Any) -> dict:
    if not isinstance(state, dict) or set(state) != {"version", "repo", "manifest", "records", "events"}:
        raise FactoryError("Invalid factory state.")
    if state["version"] != 1 or not isinstance(state["repo"], str):
        raise FactoryError("Unsupported state version or repository.")
    validate_manifest(state["manifest"])
    ids = {task["id"] for task in state["manifest"]["tasks"]}
    if not isinstance(state["records"], dict) or set(state["records"]) != ids:
        raise FactoryError("Invalid state records.")
    if not isinstance(state["events"], list):
        raise FactoryError("Invalid state event history.")
    for record in state["records"].values():
        if not isinstance(record, dict) or set(record) != {
            "status", "lease", "head", "changes", "reason", "design_approval", "gate2_evidence",
            "human_confirmation", "worker_evidence"
        } or not isinstance(record["status"], str) or record["status"] not in STATES:
            raise FactoryError("Invalid task status record.")
        if record["head"] is not None:
            wt.commit_id(record["head"])
        if record["status"] in ("submitted", "accepted") and not record["head"]:
            raise FactoryError("Submitted task has no checkpoint.")
        if record["status"] == "running" and not isinstance(record["lease"], str):
            raise FactoryError("Running task has no lease.")
        if record["status"] == "accepted" and not record["gate2_evidence"]:
            raise FactoryError("Accepted task has no gate evidence.")
    return state


def private_root(root: Path) -> None:
    wt.canonical_dir(root)
    info = root.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise FactoryError("Factory root must be private (owner, mode 0700).")


@contextmanager
def locked(root: Path) -> Iterator[dict]:
    private_root(root)
    fd = os.open(root / "coordinator.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = validate_state(read_json(root / "state.json"))
        wt.verify_repo(Path(state["repo"]), root)
        yield state


def event(state: dict, task_id: str, action: str, detail: str = "") -> None:
    state["events"].append({"time": datetime.now(timezone.utc).isoformat(),
                            "task": task_id, "action": action, "detail": detail})


def init(repo: Path, root: Path, manifest: dict) -> None:
    validate_manifest(manifest)
    wt.verify_repo(repo, root)
    if not wt.clean(repo):
        raise FactoryError("Coordinator checkout must be clean.")
    for task in manifest["tasks"]:
        wt.verify_commit(repo, task["base"])
    if root.exists() or root.is_symlink():
        raise FactoryError("Factory root already exists; never overwrite state.")
    root.mkdir(mode=0o700)
    (root / "worktrees").mkdir(mode=0o700)
    records = {task["id"]: {"status": "pending", "lease": None, "head": None,
                           "changes": [], "reason": "", "design_approval": None,
                           "gate2_evidence": None, "human_confirmation": False,
                           "worker_evidence": None}
               for task in manifest["tasks"]}
    write_state(root, {"version": 1, "repo": str(repo), "manifest": manifest,
                       "records": records, "events": []})


def get_task(state: dict, task_id: str) -> tuple[dict, dict]:
    wt.feature_id(task_id)
    for task in state["manifest"]["tasks"]:
        if task["id"] == task_id:
            return task, state["records"][task_id]
    raise FactoryError("Unknown feature.")


def path_conflict(task: dict, other: dict) -> bool:
    return any(wt.overlaps(a, b) for a in task["paths"] for b in other["paths"])


def readiness(state: dict, task: dict, *, resume: bool = False) -> str:
    records = state["records"]
    current = records[task["id"]]
    if current["status"] != ("blocked" if resume else "pending"):
        return current["status"]
    if task["tier"] == "S" and not current["design_approval"]:
        return "design_approval_required"
    repo = Path(state["repo"])
    for dep in task["depends_on"]:
        if records[dep]["status"] != "accepted":
            return "dependency_pending:" + dep
        if not wt.ancestor(repo, records[dep]["head"], task["base"]):
            return "base_missing_dependency:" + dep
    for other in state["manifest"]["tasks"]:
        if other["id"] == task["id"]:
            continue
        other_record = records[other["id"]]
        conflict = path_conflict(task, other)
        common_resource = set(x.casefold() for x in task["resources"]) & set(
            x.casefold() for x in other["resources"])
        if other_record["status"] in LOCKING and (conflict or common_resource):
            return "resource_locked:" + other["id"]
        if other_record["status"] == "accepted" and conflict:
            if not wt.ancestor(repo, other_record["head"], task["base"]):
                return "base_missing_conflicting_feature:" + other["id"]
    active = sum(r["status"] in ("running", "provisioning") for r in records.values())
    if active >= state["manifest"]["max_parallel"]:
        return "parallel_limit"
    return "ready"


def report(state: dict, root: Path) -> dict:
    rows = []
    for task in state["manifest"]["tasks"]:
        record = state["records"][task["id"]]
        public = {k: v for k, v in record.items() if k != "lease"}
        rows.append({"id": task["id"], "tier": task["tier"], "provider": task["provider"],
                     "base": task["base"], "kind": task.get("kind", "implementation"), "depends_on": task["depends_on"],
                     "worktree": str(wt.worktree_path(root, task["id"])),
                     "readiness": readiness(state, task), **public})
    return {"tasks": rows, "events": state["events"], "max_parallel": state["manifest"]["max_parallel"]}


def claim(root: Path, state: dict, task_id: str | None = None, *, kind: str = "implementation") -> dict:
    if kind not in ("implementation", "asset"):
        raise FactoryError("Unknown claim kind.")
    tasks = state["manifest"]["tasks"] if task_id is None else [get_task(state, task_id)[0]]
    candidates = [task for task in tasks if task.get("kind", "implementation") == kind
                  and readiness(state, task) == "ready"]
    if not candidates:
        raise FactoryError("No ready task; inspect report for approvals, dependencies or locks.")
    task = candidates[0]
    record = state["records"][task["id"]]
    lease = secrets.token_hex(16)
    record.update(status="provisioning", lease=lease)
    event(state, task["id"], "provisioning")
    write_state(root, state)  # durable intent before Git mutates disk
    try:
        path = wt.provision(Path(state["repo"]), root, task["id"], task["base"])
    except (FactoryError, OSError):
        record.update(status="provision_failed", lease=None,
                      reason="Provisioning failed; inspect branch/worktree before manual recovery.")
        event(state, task["id"], "provision_failed", record["reason"])
        write_state(root, state)
        raise
    record.update(status="running", head=task["base"], reason="")
    event(state, task["id"], "claimed", task["base"])
    write_state(root, state)
    return {"id": task["id"], "provider": task["provider"], "lease": lease, "base": task["base"],
            "worktree": str(path), "branch": wt.branch_name(task["id"]), "paths": task["paths"]}


def running_record(state: dict, task_id: str, lease: str) -> tuple[dict, dict]:
    task, record = get_task(state, task_id)
    if record["status"] != "running" or not isinstance(lease, str) or lease != record["lease"]:
        raise FactoryError("Stale or invalid worker lease.")
    return task, record


def submit(root: Path, state: dict, task_id: str, lease: str, head: str, evidence: str) -> None:
    task, record = running_record(state, task_id, lease)
    nonempty(evidence)
    wt.commit_id(head)
    actual, changed = wt.verify_changes(Path(state["repo"]), root, task_id, task["base"], task["paths"])
    if actual != head:
        raise FactoryError("Submitted SHA does not match actual worktree HEAD.")
    record.update(status="submitted", lease=None, head=head, changes=changed, worker_evidence=evidence,
                  reason="Awaiting Gate 2 evidence and required Tier review.")
    event(state, task_id, "submitted", head)
    write_state(root, state)


def block(root: Path, state: dict, task_id: str, lease: str, reason: str) -> None:
    _, record = running_record(state, task_id, lease)
    record.update(status="blocked", lease=None, reason=nonempty(reason))
    event(state, task_id, "blocked", reason)
    write_state(root, state)


def resume(root: Path, state: dict, task_id: str, evidence: str) -> dict:
    task, record = get_task(state, task_id)
    nonempty(evidence)
    if task.get("kind", "implementation") != "implementation":
        raise FactoryError("Asset checkpoints require separate operator reconciliation.")
    if readiness(state, task, resume=True) != "ready":
        raise FactoryError("Task cannot resume; inspect locks and prerequisites.")
    repo = Path(state["repo"])
    path = wt.worktree_path(root, task_id)
    head = wt.verify_checkout(repo, root, task_id, task["base"])
    if not wt.clean(path):
        raise FactoryError("Dirty checkpoint: inspect and commit approved changes first.")
    if head != task["base"]:
        wt.verify_changes(repo, root, task_id, task["base"], task["paths"])
    lease = secrets.token_hex(16)
    record.update(status="running", lease=lease, head=head, reason="")
    event(state, task_id, "resumed", evidence)
    write_state(root, state)
    return {"id": task_id, "provider": task["provider"], "worktree": str(path),
            "branch": wt.branch_name(task_id), "base": task["base"], "head": head,
            "paths": task["paths"], "lease": lease}


def approve_design(root: Path, state: dict, task_id: str, evidence: str) -> None:
    task, record = get_task(state, task_id)
    if task["tier"] != "S" or record["status"] != "pending":
        raise FactoryError("Design approval is only for pending Tier S tasks.")
    record["design_approval"] = nonempty(evidence)
    event(state, task_id, "design_approved", evidence)
    write_state(root, state)


def accept(root: Path, state: dict, task_id: str, evidence: str, human: bool) -> None:
    task, record = get_task(state, task_id)
    if record["status"] != "submitted":
        raise FactoryError("Only a submitted checkpoint may be accepted.")
    if task["tier"] in ("S", "A") and not human:
        raise FactoryError("Tier S/A requires explicit human confirmation.")
    nonempty(evidence)
    head, changed = wt.verify_changes(Path(state["repo"]), root, task_id, task["base"], task["paths"])
    if head != record["head"] or changed != record["changes"]:
        raise FactoryError("Submitted checkpoint has changed; acceptance refused.")
    record.update(status="accepted", gate2_evidence=evidence, human_confirmation=human,
                  reason="Checkpoint accepted; not merged.")
    event(state, task_id, "accepted", head)
    write_state(root, state)


def repin(root: Path, state: dict, task_id: str, base: str, evidence: str) -> None:
    task, record = get_task(state, task_id)
    if record["status"] != "pending":
        raise FactoryError("Only unprovisioned pending tasks may be repinned.")
    repo = Path(state["repo"])
    wt.verify_commit(repo, base)
    if not wt.ancestor(repo, task["base"], base):
        raise FactoryError("New base does not descend from original approved base.")
    nonempty(evidence)
    # Gate 1 must be re-reviewed against the new base; Tier S approval must be renewed.
    old = task["base"]
    task.update(base=base, gate1_evidence=evidence)
    record["design_approval"] = None
    event(state, task_id, "repinned", old + " -> " + base)
    write_state(root, state)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("init")
    p.add_argument("--repo", required=True, type=Path)
    p.add_argument("--manifest", required=True, type=Path)
    commands.add_parser("report")
    p = commands.add_parser("claim")
    p.add_argument("--task")
    for action in ("submit", "block", "resume", "approve-design", "accept", "repin"):
        p = commands.add_parser(action)
        p.add_argument("--task", required=True)
        if action in ("submit", "block"):
            p.add_argument("--lease", required=True)
        if action in ("resume", "approve-design", "accept", "submit", "repin"):
            p.add_argument("--evidence", required=True)
        if action == "submit":
            p.add_argument("--head", required=True)
        if action == "block":
            p.add_argument("--reason", required=True)
        if action == "accept":
            p.add_argument("--human-confirmation", action="store_true")
        if action == "repin":
            p.add_argument("--base", required=True)

    args = parser.parse_args()
    try:
        root = wt.canonical_dir(args.root, require_exists=args.command != "init")
        if args.command == "init":
            init(wt.canonical_dir(args.repo), root, read_json(args.manifest, 128 * 1024))
            output = {"status": "initialized"}
        else:
            with locked(root) as state:
                if args.command == "report":
                    output = report(state, root)
                elif args.command == "claim":
                    output = claim(root, state, args.task)
                elif args.command == "resume":
                    output = resume(root, state, args.task, args.evidence)
                else:
                    if args.command == "submit":
                        submit(root, state, args.task, args.lease, args.head, args.evidence)
                    elif args.command == "block":
                        block(root, state, args.task, args.lease, args.reason)
                    elif args.command == "approve-design":
                        approve_design(root, state, args.task, args.evidence)
                    elif args.command == "accept":
                        accept(root, state, args.task, args.evidence, args.human_confirmation)
                    elif args.command == "repin":
                        repin(root, state, args.task, args.base, args.evidence)
                    output = {"status": state["records"][args.task]["status"], "id": args.task}
        print(json.dumps(output, ensure_ascii=False))
        return 0
    except (FactoryError, OSError, ValueError) as exc:
        print(json.dumps({"status": "refused", "detail": str(exc)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
